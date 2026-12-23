"""Deutsche Klartext-Zusammenfassung eines Berichts: Befund in einem Satz, wichtigste Eckdaten, Hinweise.

Liest nur, was die Analysemodule schon gefunden haben (keine eigene Dateianalyse). Alle Zahlen in deutscher
Schreibweise (``fmt``).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from . import fmt
from .model import RISK_INFO, RISK_WARN, Report
from .sensitive import CAT_DEVICE_ID, CAT_HIDDEN, CAT_PATH, CAT_PERSON, CAT_PLACE, CAT_PROMPT, CAT_SECRET, CAT_TEXT


@dataclass
class Fact:
    label: str
    value: str
    risk: str = ""
    link: str = ""  # nur zum selbst Öffnen im Browser; remmeta ruft nichts ab
    note: str = ""


@dataclass
class Finding:
    level: str  # "warn", "info" oder "ok"
    text: str
    where: str = ""  # eingebettete Datei, aus der der Hinweis stammt


@dataclass
class Summary:
    verdict: str  # ein Satz: was die Datei verrät
    level: str  # "warn", "info", "ok" oder "unsure" (nicht sicher beurteilbar, nie als sauber melden)
    headline: str  # Typ, Abmessungen/Dauer, Größe
    facts: list[Fact] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    marks: list[str] = field(default_factory=list)  # Begriffe im Befund, die die Oberfläche hervorhebt
    pairs: list[dict[str, Any]] = field(default_factory=list)  # Bild + abweichendes Vorschaubild (nebeneinander)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------------------------------------------
# Zugriff auf Engine-Werte


def _empty(v) -> bool:
    if v is None:
        return True
    s = str(v).strip()
    return s in ("", "0", "0 s", "None", "Unknown", "unknown") or s.startswith(("0000:00:00", "(Binary data"))


class _Tags:
    """Engine-Felder nach Name; je Name der erste nicht leere Wert (Gruppen in Berichtsreihenfolge)."""

    def __init__(self, r: Report):
        self.by_group: dict[str, dict[str, Any]] = {}
        self.first: dict[str, Any] = {}
        for g, fields in r.groups.items():
            if not g.startswith(("ExifTool:", "ffprobe:", "MediaInfo:")):
                continue
            d = self.by_group.setdefault(g, {})
            for f in fields:
                if f.note.startswith("ungültig"):
                    continue  # z. B. GPS ohne Satellitenempfang: Zufallswerte
                d.setdefault(f.name, f.value)
                if not _empty(f.value):
                    # Vorschaubild-IFD und einzelne Spuren nicht für Datei-Eckdaten verwenden
                    # ICC-Profil: „DeviceManufacturer“ ist der Hersteller des Farbprofils, nicht die Kamera
                    if g in ("ExifTool: IFD1",) or g.startswith(("ExifTool: Track", "ExifTool: ICC")):
                        continue
                    self.first.setdefault(f.name, f.value)

    def get(self, *names: str):
        for n in names:
            if n in self.first:
                return self.first[n]
        return None

    def group(self, name: str) -> dict[str, Any]:
        return self.by_group.get(name, {})

    def groups_with(self, prefix: str):
        return [(g, d) for g, d in self.by_group.items() if g.startswith(prefix)]


# ---------------------------------------------------------------------------------------------------------------
# Einzelne Eckdaten


def _dimensions(t: _Tags) -> tuple[int, int] | None:
    size = t.get("ImageSize")
    if size and re.match(r"^\d+[x ]\d+$", str(size)):
        w, h = re.split(r"[x ]", str(size))
        return int(w), int(h)
    w, h = fmt.parse_number(t.get("ImageWidth")), fmt.parse_number(t.get("ImageHeight"))
    if w and h:
        return int(w), int(h)
    for _, d in t.groups_with("ffprobe: Spur"):
        if d.get("width") and d.get("height"):
            return int(d["width"]), int(d["height"])
    return None


def _seconds(value) -> float | None:
    if value is None:
        return None
    s = str(value).strip()
    m = re.match(r"^(\d+):(\d{2}):(\d{2}(?:\.\d+)?)", s)
    if m:
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    return fmt.parse_number(s)


def _duration(t: _Tags) -> float | None:
    d = t.group("ffprobe: Container").get("duration")
    sec = _seconds(d) if d else None
    if not sec:
        sec = _seconds(t.get("Duration"))
    return sec if sec and sec > 0 else None


_DMS = re.compile(r"(\d+(?:\.\d+)?)\s*deg\s*(?:(\d+(?:\.\d+)?)'\s*)?(?:(\d+(?:\.\d+)?)\"\s*)?([NSEW])?")
_ISO6709 = re.compile(r"^([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)")


def _dms(match: re.Match, ref: str = "") -> float:
    deg, mins, secs, hemi = match.groups()
    v = float(deg) + float(mins or 0) / 60 + float(secs or 0) / 3600
    hemi = hemi or ref[:1].upper()
    return -v if hemi in ("S", "W") else v


def gps(t: _Tags) -> tuple[float, float] | None:
    """Koordinaten als Dezimalgrad aus ExifTool (Composite, GPS, QuickTime) oder ffprobe (ISO 6709)."""
    for name in ("GPSPosition", "GPSCoordinates"):
        v = t.get(name)
        if v:
            ms = list(_DMS.finditer(str(v)))
            if len(ms) >= 2:
                return _dms(ms[0]), _dms(ms[1])
            m = re.match(r"^\s*(-?\d+(?:\.\d+)?)[ ,]+(-?\d+(?:\.\d+)?)", str(v))
            if m:
                return float(m.group(1)), float(m.group(2))
    lat, lon = t.get("GPSLatitude"), t.get("GPSLongitude")
    if lat and lon:
        ml, mo = _DMS.search(str(lat)), _DMS.search(str(lon))
        if ml and mo:
            return (_dms(ml, str(t.get("GPSLatitudeRef") or "")), _dms(mo, str(t.get("GPSLongitudeRef") or "")))
        a, b = fmt.parse_number(lat), fmt.parse_number(lon)
        if a is not None and b is not None:
            return a, b
    for name, v in t.first.items():
        if "location" in name.lower() or "ISO6709" in name:
            m = _ISO6709.match(str(v).strip())
            if m:
                return float(m.group(1)), float(m.group(2))
    return None


def _gps_text(lat: float, lon: float) -> str:
    return (f"{fmt.num(abs(lat), 5)}° {'N' if lat >= 0 else 'S'}, "
            f"{fmt.num(abs(lon), 5)}° {'O' if lon >= 0 else 'W'}")


def osm_link(lat: float, lon: float) -> str:
    return f"https://www.openstreetmap.org/?mlat={lat:.6f}&mlon={lon:.6f}#map=16/{lat:.6f}/{lon:.6f}"


def _distinct(values: list[Any], limit: int = 3) -> str:
    seen: list[str] = []
    for v in values:
        s = ", ".join(map(str, v)) if isinstance(v, list) else str(v)
        s = s.strip()
        if s and not _empty(s) and s not in seen:
            seen.append(s)
    text = "; ".join(x if len(x) <= 120 else x[:117] + "…" for x in seen[:limit])
    return text + (f" (+{len(seen) - limit})" if len(seen) > limit else "")


_PERSON_TAGS = ("Artist", "Author", "Authors", "Creator", "By-line", "Byline", "OwnerName", "CameraOwnerName",
                "Owner", "LastModifiedBy", "Copyright", "CopyrightNotice", "Rights", "Company", "Manager",
                "Publisher", "Photographer", "Composer", "Performer", "Writer-Editor", "CaptionWriter", "AppleID",
                "PurchaseAccount", "Email", "Contact", "Tag artist", "Tag author", "Tag copyright", "director",
                "performer", "composer")
_TEXT_TAGS = ("Title", "XPTitle", "Subject", "Description", "ImageDescription", "Caption-Abstract", "Comment",
              "UserComment", "XPComment", "Keywords", "XPKeywords", "Tag title", "Tag comment", "Tag description")
_DATE_TAGS = ("DateTimeOriginal", "SubSecDateTimeOriginal", "CreateDate", "MediaCreateDate", "DateCreated",
              "CreationDate", "DateTimeCreated", "Tag creation_time", "ModifyDate", "MetadataDate",
              "ActionsWhen")  # C2PA-Bearbeitungsschritte (Liste: erster Wert)
_SOFTWARE_TAGS = ("Software", "CreatorTool", "Producer", "HistorySoftwareAgent", "Application", "Encoder",
                  "Tag encoder", "writing_application", "ProcessingSoftware", "Vendor")


# Im PDF-Infobereich ist „Creator“ das Programm, mit dem das Original erstellt wurde (z. B. Word), keine Person
_SOFTWARE_IN_GROUP = {"ExifTool: PDF": {"Creator"}}


def _values(r: Report, names: tuple[str, ...]) -> list[Any]:
    """Alle nicht leeren Werte dieser Feldnamen aus den Engine-Gruppen (Vorschaubild-IFD ausgenommen)."""
    software = names is _SOFTWARE_TAGS
    out = []
    for g, fields in r.groups.items():
        if not g.startswith(("ExifTool:", "ffprobe:", "MediaInfo:")) or g in ("ExifTool: IFD1", "ExifTool: CBOR"):
            continue  # CBOR (C2PA): Titel = Name einer Ausgangsdatei, steht unter „C2PA“
        moved = _SOFTWARE_IN_GROUP.get(g, set())
        out += [f.value for f in fields if not _empty(f.value)
                and ((f.name in names and f.name not in moved) or (software and f.name in moved))]
    return out


def _first_date(t: _Tags) -> str | None:
    for name in _DATE_TAGS:
        v = t.get(name)
        if v and not _empty(v):
            return fmt.date(str(v[0] if isinstance(v, (list, tuple)) and v else v).split(", ")[0])
    return None


# ---------------------------------------------------------------------------------------------------------------
# Befund


_CATEGORY_ORDER = ["mögliche Zugangsdaten", "Standort", "Namen", "Kommentare", "versteckte Inhalte", "frühere Fassungen",
                   "Seriennummern",
                   "KI-Prompt",
                   "Download-Herkunft", "Pfade oder Adressen", "Verweise ins Internet", "Datum im Dateinamen",
                   "abweichendes Vorschaubild", "versteckte Zusatzdaten"]
# Gruppen der Spezial-Analysen, deren auffällige Felder eine feste Kategorie haben
_GROUP_CATEGORY = {"Vorschaubilder": "abweichendes Vorschaubild", "Zusatzteile (MPF/XMP)": "versteckte Zusatzdaten",
                   "MKV-Anhänge": "versteckte Zusatzdaten", "PDF-Fassungen": "frühere Fassungen",
                   "Office-Fassungen": "frühere Fassungen"}
# Herkunft eingebetteter Dateien, die nur ein früherer Stand derselben Datei sind (Hinweise nicht wiederholen)
REVISION_ORIGINS = ("PDF: frühere Fassung", "OpenDocument: gespeicherte Version")


def _categories(r: Report, t: _Tags) -> list[str]:
    cats: set[str] = set()
    for g, fields in r.groups.items():
        for f in fields:
            if f.risk != RISK_WARN or _empty(f.value):
                continue
            if g in _GROUP_CATEGORY and f.cat in ("", CAT_TEXT):
                cats.add(_GROUP_CATEGORY[g])
            elif f.cat == CAT_SECRET:
                cats.add("mögliche Zugangsdaten")
            elif f.cat == CAT_HIDDEN:
                cats.add("versteckte Inhalte")
            elif f.cat == CAT_PATH:
                cats.add("Pfade oder Adressen")
            elif f.cat == CAT_PLACE:
                cats.add("Standort")
            elif f.cat == CAT_DEVICE_ID or "Seriennummer" in f.note:
                cats.add("Seriennummern")
            elif f.cat == CAT_PROMPT:
                cats.add("KI-Prompt")
            elif f.cat == CAT_PERSON:
                cats.add("Namen")
            elif f.cat == CAT_TEXT:
                comment = f.name in _TEXT_TAGS or any(w in f.name for w in ("Kommentar", "Liedtext", "Beschreibung",
                                                                            "Titel", "Notiz", "Comment"))
                cats.add("Kommentare" if comment else "Namen")
            elif "Internet" in f.note:
                cats.add("Verweise ins Internet")
            elif g == "SVG-Spuren":
                cats.add("Pfade oder Adressen")
            elif g.startswith(("Alternative Datenströme", "Erweiterte Attribute", "AppleDouble")):
                cats.add("Download-Herkunft")
            elif g == "Lesbare Texte":
                cats.add("Pfade oder Adressen")
            elif g == "Dateiname":
                cats.add("Datum im Dateinamen")
            elif g.startswith(("Angehängte Daten", "Eingebettete Dateien")):
                cats.add("versteckte Zusatzdaten")
    if any("eingebettete Datei" in w or "nach dem regulären Dateiende" in w or "angehängt" in w for w in r.warnings):
        cats.add("versteckte Zusatzdaten")
    return [c for c in _CATEGORY_ORDER if c in cats]


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " und " + items[-1]


# Hinweise in Klartext für die Zusammenfassung; die Fachbegriffe stehen in den Gruppen darunter
_PLAIN: list[tuple[re.Pattern[str], Any]] = [
    (re.compile(r"^Download-Herkunft gespeichert \(Zone\.Identifier mit Adresse\)$"),
     "Windows hat gespeichert, von welcher Internetadresse die Datei heruntergeladen wurde"),
    (re.compile(r"^Datei ist als Download markiert \(Zone\.Identifier\)$"),
     "Windows hat vermerkt, dass die Datei aus dem Internet heruntergeladen wurde"),
    (re.compile(r"^Download-Adresse gespeichert \(kMDItemWhereFroms\)$"),
     "macOS hat gespeichert, von welcher Internetadresse die Datei heruntergeladen wurde"),
    (re.compile(r"^Datei ist als Download markiert \(com\.apple\.quarantine\)$"),
     "macOS hat vermerkt, dass die Datei aus dem Internet heruntergeladen wurde"),
    (re.compile(r"^AppleDouble-Daten vom Mac vorhanden"),
     "Zusatzdaten vom Mac vorhanden (können z. B. Herkunft oder Schlagwörter enthalten)"),
    (re.compile(r"^(.+) Daten nach dem regulären Dateiende \((.*)\)$"),
     lambda m: f"Hinter dem Ende der eigentlichen Datei hängen weitere Daten: {m.group(1)} ({m.group(2)})"),
    (re.compile(r"^(\d+) eingebettete Datei\(en\) per Signatur gefunden$"),
     lambda m: "In der Datei steckt eine weitere Datei" if m.group(1) == "1"
     else f"In der Datei stecken {m.group(1)} weitere Dateien"),
    (re.compile(r"^(\d+) Bytes vor dem ZIP-Inhalt"),
     lambda m: f"Vor dem eigentlichen ZIP-Inhalt stehen {m.group(1)} Bytes fremde Daten"),
    (re.compile(r"^ID3: (.*?)(?: \([A-Z0-9]{4}\))?$"), lambda m: m.group(1)[:1].upper() + m.group(1)[1:]),
]


def plain(warning: str) -> str:
    for pat, repl in _PLAIN:
        m = pat.match(warning)
        if m:
            return repl(m) if callable(repl) else repl
    return warning


def _embedded_text(r: Report) -> str:
    """„2“ bzw. „2, darin 3 weitere“: direkt enthaltene Dateien und tiefer verschachtelte (überall gleich gezählt)."""
    direct = len(r.children)
    deeper = sum(1 for _ in r.walk()) - 1 - direct
    return fmt.num(direct) + (f", darin {fmt.num(deeper)} weitere" if deeper else "")


def _child_risky(r: Report) -> int:
    return sum(1 for c in r.children for x in c.walk() if any(f.risk == RISK_WARN for fs in x.groups.values()
                                                              for f in fs))


# Hinweise auf eine beschädigte oder abgeschnittene Datei: eigene Leser (Felder „Hinweis“/„Fehler“, Strukturnotizen)
# und ExifTool (Warning/Error, englisch). Bewusst nicht: „Unknown file type“, „encrypted“, Kodierungshinweise.
_DAMAGE_RE = re.compile(r"abgeschnitten|vorzeitig|beschädigt|nicht (?:vollständig )?lesbar|nicht auswertbar|"
                        r"endet mitten|länger als die Datei|truncated|corrupt|(?<!^File )format error|error reading|"
                        r"bad (?:font table|offset)|invalid xref|unknown trailer|missing \d+ bytes|malformed|"
                        r"unexpected end|end of (?:file|data)", re.I)
_DAMAGE_FIELDS = ("Hinweis", "Fehler", "Warning", "Error")


def damage_hints(r: Report) -> list[str]:
    """Alle Hinweise darauf, dass die Datei beschädigt oder abgeschnitten ist (ohne Doppelungen)."""
    out = [str(f.value) for fs in r.groups.values() for f in fs
           if f.name in _DAMAGE_FIELDS and _DAMAGE_RE.search(str(f.value))]
    out += [w for w in r.warnings if _DAMAGE_RE.search(w)]
    return list(dict.fromkeys(out))


def summarize(r: Report) -> Summary:
    t = _Tags(r)
    facts: list[Fact] = []

    # Eckdaten
    dims = _dimensions(t)
    dur = _duration(t)
    head = [r.label]
    if dims and r.family not in ("audio",):
        head.append(f"{fmt.num(dims[0])} × {fmt.num(dims[1])} Pixel")
    if dur:
        head.append(fmt.duration(dur))
    head.append(fmt.size(r.size, exact=False))

    # Nur was etwas verrät. Technische Angaben (Abmessungen, Dauer, Spuren, Seiten, Größe) stehen unten bei den
    # Metadaten und nicht noch einmal hier (keine Doppelungen in der Zusammenfassung).
    ext = r.field("Dateityp", "Endung")
    if ext and ext.risk == RISK_WARN:
        facts.append(Fact("Dateityp", f"{r.label} – {ext.value}", RISK_WARN))

    when = _first_date(t)
    if when:
        facts.append(Fact("Zeitpunkt laut Metadaten", when, RISK_INFO))
    make, model = t.get("Make", "DeviceManufacturer"), t.get("Model", "CameraModelName", "DeviceModel")
    if make or model:
        dev = str(model or "") if model and make and str(model).lower().startswith(str(make).lower()) else \
            " ".join(str(x) for x in (make, model) if x)
        lens = str(t.get("LensModel", "LensID") or "").strip()
        lens_make = str(t.get("LensMake") or "").strip()
        if lens and lens_make and lens_make.lower() not in lens.lower() and lens_make.lower() not in dev.lower():
            lens = f"{lens_make} {lens}"  # Fremdobjektiv: Hersteller gehört dazu
        facts.append(Fact("Gerät", dev + (f" (Objektiv {lens})" if lens else ""), RISK_INFO))
    sw = _distinct(_values(r, _SOFTWARE_TAGS), 2)
    if sw:
        facts.append(Fact("Software", sw, RISK_INFO))
    people = _distinct(_values(r, _PERSON_TAGS) + _special_people(r))
    if people:
        facts.append(Fact("Personen", people, RISK_WARN))
    texts = _distinct(_values(r, _TEXT_TAGS), 2)
    if texts:
        facts.append(Fact("Texte", texts, RISK_WARN))
    # ohne HostComputer: bei Apple der Modellname („iPhone 15 Pro“), keine Kennung (TB1d3)
    serial = _distinct(_values(r, ("SerialNumber", "BodySerialNumber", "InternalSerialNumber", "LensSerialNumber",
                                   "CameraSerialNumber", "ImageUniqueID")), 2)
    if serial:
        facts.append(Fact("Seriennummer/Kennung", serial, RISK_WARN))
    screen = [r.field("Bildschirmprofil (ICC)", n) for n in ("Bildschirm-Hersteller", "Bildschirm-Modell",
                                                            "Bildschirm-Seriennummer")]
    if any(screen):
        maker, model, sn = (str(x.value) if x else "" for x in screen)
        facts.append(Fact("Bildschirm (Farbprofil)", ", ".join(x for x in (maker, model and f"Modell {model}",
                                                                          sn and f"Seriennummer {sn}") if x),
                          RISK_WARN if sn else RISK_INFO))
    gps_field = r.field("Standort (GPS)", "Koordinaten")
    coords = gps(t)
    if gps_field is not None and "ungültig" in str(gps_field.value):
        coords = None  # Gerät ohne Satellitenempfang: Koordinaten sind Zufallswerte
    if coords:
        facts.append(Fact("Standort", _gps_text(*coords), RISK_WARN, link=osm_link(*coords),
                          note="Karte öffnet sich im Browser; remmeta selbst sendet nichts"))
    _special_facts(r, facts)
    downloads = [f.value for g, fs in r.groups.items() for f in fs
                 if f.risk == RISK_WARN and (f.name in ("Download-Adresse", "Verweisende Seite")
                                             or f.name.endswith("kMDItemWhereFroms"))]
    if downloads:
        facts.append(Fact("Heruntergeladen von", _distinct(downloads, 2), RISK_WARN))
    origin = r.field("Dateiname", "Herkunft")
    if origin:
        link = r.field("Dateiname", "Möglicher Link (nur zum selbst Öffnen)")
        value, note = str(origin.value), ""
        m = re.match(r"^(.*) \(([^()]*)\)$", value)
        if m:
            value, note = m.group(1), m.group(2)
        facts.append(Fact("Herkunft laut Dateiname", value, origin.risk, link=str(link.value) if link else "",
                          note=note))
    name_date = r.field("Dateiname", "Datum im Namen")
    if name_date:
        facts.append(Fact("Datum im Dateinamen", str(name_date.value), RISK_WARN))
    if r.children:
        facts.append(Fact("Eingebettete Dateien", _embedded_text(r) + (" (mit eigenen Auffälligkeiten)"
                                                                         if _child_risky(r) else "")))

    # Hinweise (allgemeine Warnungen weglassen, die oben schon als Eckdatum stehen)
    shown = {f.label for f in facts}
    covered = {"Namen, Kommentare oder Beschreibungen vorhanden": bool({"Personen", "Texte", "Käufer (iTunes)"} & shown),
               "Seriennummer oder Geräte-Kennung vorhanden": "Seriennummer/Kennung" in shown,
               "Standortangaben (GPS/Ort) vorhanden": bool({"Standort", "GPS-Verlauf", "GPS-Daten"} & shown),
               "Dateiname enthält ein Datum": "Datum im Dateinamen" in shown,
               "Download-Herkunft gespeichert (Zone.Identifier mit Adresse)": "Heruntergeladen von" in shown,
               "Download-Adresse gespeichert (kMDItemWhereFroms)": "Heruntergeladen von" in shown}
    covered_prefix = [(pre, label) for pre, label in (("KI-Kennzeichen:", "KI-Kennzeichen"),
                                                      ("GPS-Verlauf mit", "GPS-Verlauf"),
                                                      ("GPS-Daten:", "GPS-Daten"),
                                                      ("Herkunftsnachweis (C2PA)", "Herkunftsnachweis"),
                                                      ("Kaufdaten aus dem iTunes Store", "Käufer (iTunes)"))
                      if label in shown]
    findings = [Finding("warn", plain(w)) for w in r.warnings
                if not covered.get(w) and not any(w.startswith(pre) for pre, _ in covered_prefix)]
    seen = set(r.warnings)
    for x, again in _walk_children(r):
        # in früheren Fassungen (und deren Inhalt) nur melden, was dort zusätzlich auffällt
        findings += [Finding("warn", plain(w), where=x.name) for w in x.warnings
                     if not (again and (w in seen or (x.name, w) in seen))]
        seen.update((x.name, w) for w in x.warnings)
    if r.skipped_children:
        findings.append(Finding("info", f"{len(r.skipped_children)} eingebettete Datei(en) wegen Limits nicht "
                                        "untersucht"))
    for e in r.errors:
        findings.append(Finding("info", f"Analyse unvollständig: {e.split(':', 1)[0]} ist fehlgeschlagen"))

    # Befund in einem Satz
    cats = _categories(r, t)
    child_cats = sorted({c for ch in r.children for x in ch.walk() for c in _categories(x, _Tags(x))},
                        key=_CATEGORY_ORDER.index)
    minor: list[str] = []
    if cats:
        verdict, level = f"Verrät {_join(cats)}.", "warn"
    elif child_cats:
        verdict, level = f"Eingebettete Dateien verraten {_join(child_cats)}.", "warn"
    else:
        minor = [x for x, ok in (("Gerät", make or model), ("Software", sw), ("Zeitpunkt", when)) if ok]
        if minor:
            verdict, level = f"Nichts über Person oder Ort gefunden; nur {_join(minor)}.", "info"
        else:
            verdict, level = "Keine Metadaten gefunden, die etwas über Person, Ort oder Gerät verraten.", "ok"
    if level == "ok" and any(f.level == "warn" for f in findings):
        verdict, level = ("Keine Metadaten über Person, Ort oder Gerät gefunden; die Hinweise unten trotzdem "
                          "beachten.", "info")
    if level in ("ok", "info") and r.kind == "unknown":
        verdict, level = "Nicht sicher beurteilbar: unbekannter Dateityp.", "unsure"
        findings.insert(0, Finding("info", "remmeta kennt dieses Format nicht und findet darin keine bekannten "
                                           "Metadaten. Das heißt nicht, dass die Datei nichts verrät."))
    elif level == "ok" and r.errors:
        verdict, level = "Nicht sicher beurteilbar: Die Untersuchung war unvollständig.", "unsure"
    if level == "warn" and cats and child_cats and set(child_cats) - set(cats):
        verdict = verdict[:-1] + f"; eingebettete Dateien zusätzlich {_join([c for c in child_cats if c not in cats])}."
    broken = damage_hints(r)
    if broken:
        # Zu lange Gründe nach dem ersten Satzteil kürzen; ein mitten abgeschnittener Text wäre nicht übersetzbar
        reason = broken[0] if len(broken[0]) <= 160 else broken[0].split("; ")[0]
        reason = reason if len(reason) <= 200 else reason[:197] + "…"
        findings.insert(0, Finding("info", f"Die Datei scheint beschädigt oder abgeschnitten ({reason}). Metadaten "
                                           "sind deshalb womöglich nur teilweise gelesen."))
        if level in ("ok", "info"):
            verdict = "Nicht sicher beurteilbar: Die Datei scheint beschädigt oder abgeschnitten." + (
                f" Gefunden: {_join(minor)}." if minor else "")
            level = "unsure"
    if level == "ok" and origin:
        findings.append(Finding("info", "Plattformen wie Pinterest, WhatsApp oder Discord entfernen beim "
                                        "Hochladen meist alle Metadaten; das Original kann mehr enthalten."))
    marks = list(dict.fromkeys(cats + child_cats)) if level == "warn" else []
    return Summary(verdict=verdict, level=level, headline=", ".join(head), facts=facts, findings=findings,
                   marks=marks, pairs=_pairs(r))


# Gruppen der Spezial-Analysen, deren Namen schon eine eigene Eckdaten-Zeile haben
_PEOPLE_SKIP = ("iTunes-Kauf", "PDF-Fassungen")


def _walk_children(r: Report, inside: bool = False):
    """Alle eingebetteten Dateien mit der Angabe, ob sie in einer früheren Fassung derselben Datei stecken."""
    for c in r.children:
        again = inside or c.origin.startswith(REVISION_ORIGINS)
        yield c, again
        yield from _walk_children(c, again)


def _special_people(r: Report) -> list[Any]:
    """Namen aus den Spezial-Analysen (Kommentar-Autoren, Signaturen, Benutzernamen aus Pfaden …)."""
    return [f.value for g, fs in r.groups.items() if not g.startswith(("ExifTool:", "ffprobe:", "MediaInfo:"))
            and g not in _PEOPLE_SKIP for f in fs if f.cat == CAT_PERSON and f.risk == RISK_WARN
            and len(str(f.value)) <= 120]


def _first(r: Report, group: str, *names: str):
    for n in names:
        f = r.field(group, n)
        if f is not None and not _empty(f.value):
            return f
    return None


def _special_facts(r: Report, facts: list[Fact]) -> None:
    """Eckdaten aus den Spezial-Analysen (KI, C2PA, GPS-Verlauf, Live Photo, Zeitzone …)."""
    ai = _first(r, "KI-Kennzeichen", "Erzeugt mit", "Quellenart (IPTC)", "Hinweis auf KI-Programm")
    if ai:
        prompt = r.field("KI-Kennzeichen", "Prompt")
        facts.append(Fact("KI-Kennzeichen", str(ai.value) + ("; Prompt eingebettet" if prompt else ""),
                          RISK_WARN if prompt else RISK_INFO,
                          note="Erzeugungsdaten stehen im Abschnitt „KI-Kennzeichen“" if prompt else ""))
    c2pa = r.groups.get("C2PA (Content Credentials)")
    if c2pa:
        gen = _first(r, "C2PA (Content Credentials)", "Erstellt mit")
        facts.append(Fact("Herkunftsnachweis", "C2PA" + (f", erstellt mit {gen.value}" if gen else ""), RISK_INFO,
                          note="signierte Angaben zu Herkunft und Bearbeitung"))
    pts = r.field("Telemetrie (GPS-Verlauf)", "Messpunkte")
    if pts is not None:
        dist = r.field("Telemetrie (GPS-Verlauf)", "Strecke")
        facts.append(Fact("GPS-Verlauf", str(pts.value).split(" (")[0] + " Messpunkte" +
                          (f", {str(dist.value).split(' (')[0]}" if dist else ""), RISK_WARN))
    buyer = next((f for f in r.groups.get("iTunes-Kauf", []) if f.risk == RISK_WARN), None)
    if buyer:
        facts.append(Fact("Käufer (iTunes)", str(buyer.value), RISK_WARN, note=buyer.name))
    live = r.field("Apple-Kennungen", "Live-Photo-ID")
    if live:
        facts.append(Fact("Verknüpfung", f"Teil eines Live Photos (ID {live.value})", RISK_INFO,
                          note="das zugehörige Foto bzw. Video trägt dieselbe ID"))
    zone = _first(r, "Aufnahmezeit", "Zeitzone (angegeben)", "Zeitzone (abgeleitet)")
    if zone:
        facts.append(Fact("Zeitzone", str(zone.value), RISK_INFO, note=zone.note))
    packer = next((p for g in ("ZIP-Archiv", "TAR-Archiv", "RAR-Archiv", "CAB-Archiv")
                   if (p := _first(r, g, "Packprogramm (Vermutung)"))), None)
    if packer and packer.risk:
        facts.append(Fact("Gepackt mit", str(packer.value).split(" – ")[0].split(" (")[0], RISK_INFO,
                          note="Vermutung aus typischen Spuren im Archiv"))
    mailer = _first(r, "E-Mail", "Mail-Programm (User-Agent)", "Mail-Programm (X-Mailer)", "Mail-Programm (Vermutung)")
    if mailer:
        facts.append(Fact("Gesendet mit", str(mailer.value)[:80], RISK_INFO, note=mailer.name))
    ip = r.field("E-Mail: Serverweg", "IP-Adresse des Absenders") or \
        _first(r, "E-Mail", "IP-Adresse des Absenders (X-Originating-IP)", "IP-Adresse des Absenders (X-Sender-IP)")
    if ip:
        facts.append(Fact("IP-Adresse des Absenders", str(ip.value), RISK_WARN,
                          note="verrät Internetanbieter und ungefähren Ort"))
    made = _first(r, "E-Book", "Erstellt/bearbeitet mit (Vermutung)") or _first(r, "Schrift", "Erstellt mit (Vermutung)")
    if made:
        tools = [str(f.value) for g in ("E-Book", "Schrift") for f in r.groups.get(g, []) if f.name == made.name]
        facts.append(Fact("Erstellt mit", ", ".join(tools[:3]), RISK_INFO, note="Vermutung aus Spuren in der Datei"))
    geo = r.field("Geodaten", "Punkte gesamt")
    if geo:
        dist = r.field("Geodaten", "Strecke gesamt")
        first = r.field("Geodaten", "Erster Punkt")
        coords = [float(x) for x in str(first.value).split(", ")] if first else []
        facts.append(Fact("GPS-Daten", str(geo.value) + (f", {dist.value}" if dist else ""), geo.risk or RISK_INFO,
                          link=osm_link(*coords) if len(coords) == 2 else "",
                          note="Karte (erster Punkt) öffnet sich im Browser; remmeta selbst sendet nichts"
                          if len(coords) == 2 else ""))
    for g in ("Geodaten", "Torrent", "3D/CAD-Datei"):
        made_by = _first(r, g, "Erstellt mit", "Erstellt mit (Vermutung)")
        if made_by:
            facts.append(Fact("Erstellt mit", str(made_by.value)[:80], RISK_INFO, note=made_by.name))
    db_app = r.field("SQLite-Datenbank", "Programm (Vermutung)")
    if db_app:
        facts.append(Fact("Datenbank von", str(db_app.value), RISK_INFO, note="erkannt an den Tabellennamen"))
    saved = r.field("JPEG-Speicherung", "Erkannt an den Tabellen")
    if saved and saved.risk:
        facts.append(Fact("Zuletzt gespeichert mit", str(saved.value), RISK_INFO,
                          note="erkannt an der Art der JPEG-Komprimierung"))


def _pairs(r: Report) -> list[dict[str, Any]]:
    """Bild und abweichendes eingebettetes Vorschaubild, für die Anzeige nebeneinander."""
    if not r.preview:
        return []
    out = []
    for f in r.groups.get("Vorschaubilder", []):
        if f.risk != RISK_WARN:
            continue
        tag = f.key.rsplit(".", 1)[0].split("_", 1)[-1]
        child = next((c for c in r.children if c.name == f.key or f"ExifTool ({tag})" in c.origin), None)
        if child is None or not child.preview:
            continue
        out.append({"label": f.name, "text": str(f.value), "main": r.preview, "other": child.preview,
                    "where": child.name})
    return out
