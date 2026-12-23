"""Quelle und Ziel lesen und die Feldliste bauen (PLAN-UEBERTRAGEN.md Abschnitt 3, Schritte 1–5).

Gelesen wird nur leicht: ExifTool (zweimal: Rohwerte mit ``-n`` zum Schreiben/Vergleichen, lesbare Werte für die
Anzeige) und die Dateisystem-Zeiten. Die volle Anzeigen-Analyse wäre bei großen Videos viel zu langsam.
"""

from __future__ import annotations

import datetime as dt
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..core import filetimes
from ..core.detect import FileKind, detect
from ..core.exiftool import ExifTool, ExifToolError, shared
from ..inspect import fmt
from ..inspect.model import RISK_INFO, RISK_WARN
from ..inspect.special import empty
from ..inspect.special.timeinfo import derive_offset
from ..inspect.special.timeinfo import parse as parse_date
from . import fields as F

_ISO = re.compile(r"^\d{4}-\d\d-\d\d[T ]\d\d:\d\d")
READ_ARGS = ("-j", "-a", "-G1", "-api", "QuickTimeUTC", "-api", "LargeFileSupport=1")
SKIP_GROUPS = ("System", "File", "ExifTool", "Composite")
DAY_NS = 86400 * filetimes.NS


# --- Zeitpunkt mit Zeitzone -------------------------------------------------------------------------


@dataclass(frozen=True)
class Moment:
    local: dt.datetime  # Ortszeit ohne Zone
    offset: dt.timedelta | None  # Ortszeit − UTC; None = unbekannt
    assumed: bool = False  # Zone nur angenommen (Zeitzone dieses Rechners an diesem Tag)
    origin: str = ""  # Quell-Tag

    @classmethod
    def from_value(cls, value: Any, origin: str = "") -> Moment | None:
        if empty(value):
            return None
        if isinstance(value, str) and _ISO.match(value):  # 2026-12-01T14:30:00 (Vorbis, ID3v2.4)
            value = value[:10].replace("-", ":") + " " + value[11:]
        p = parse_date(value)
        if not p:
            return None
        # QuickTime-Zeiten sind UTC; die Zone, mit der ExifTool (QuickTimeUTC) sie zeigt, ist nur die dieses Rechners
        assumed = p[1] is not None and origin.partition(":")[0].startswith(("QuickTime", "Track"))
        return cls(p[0], p[1], assumed, origin)

    def with_zone(self) -> Moment:
        """Zone ergänzen, falls unbekannt: Zeitzone dieses Rechners für genau dieses Datum (Sommerzeit)."""
        if self.offset is not None:
            return self
        try:
            off = self.local.astimezone().utcoffset()
        except (OverflowError, OSError, ValueError):
            off = dt.timedelta(0)
        return Moment(self.local, off, True, self.origin)

    def utc(self) -> dt.datetime | None:
        return None if self.offset is None else self.local - self.offset

    def epoch_ns(self) -> int:
        m = self.with_zone()
        u = m.local - m.offset
        return int((u - dt.datetime(1970, 1, 1)).total_seconds()) * filetimes.NS

    def local_str(self) -> str:
        return self.local.strftime("%Y:%m:%d %H:%M:%S")

    def offset_str(self) -> str:
        assert self.offset is not None
        mins = round(self.offset.total_seconds() / 60)
        sign = "+" if mins >= 0 else "-"
        h, m = divmod(abs(mins), 60)
        return f"{sign}{h:02d}:{m:02d}"

    def zoned_str(self) -> str:
        return self.local_str() + self.offset_str()

    @property
    def exact(self) -> bool:
        """Zeitpunkt exakt bekannt (QuickTime-UTC), auch wenn die angezeigte Zone nur die dieses Rechners ist."""
        return self.origin.partition(":")[0].startswith(("QuickTime", "Track"))

    def show(self) -> str:
        s = self.local.strftime("%d.%m.%Y %H:%M:%S")
        if self.offset is not None:
            s += f" {self.offset_str()}" + (" (Zone angenommen)" if self.assumed and not self.exact else "")
        return s

    def same_as(self, other: Moment) -> bool:
        if self.offset is not None and other.offset is not None:
            return abs((self.utc() - other.utc()).total_seconds()) < 1
        return abs((self.local - other.local).total_seconds()) < 1


_CREATE_ORDER = (
    ("Keys:CreationDate", None),
    ("ExifIFD:DateTimeOriginal", "ExifIFD:OffsetTimeOriginal"),
    ("XMP-photoshop:DateCreated", None),
    ("XMP-exif:DateTimeOriginal", None),
    ("QuickTime:CreateDate", None),  # mit QuickTimeUTC gelesen: echter Zeitpunkt
    ("ExifIFD:CreateDate", "ExifIFD:OffsetTimeDigitized"),
    ("XMP-xmp:CreateDate", None),
    ("UserData:DateTimeOriginal", None),
    ("ItemList:ContentCreateDate", None),
    ("PDF:CreateDate", None),
    ("ID3v2_4:RecordingTime", None),
    ("Vorbis:Date", None),
    ("RIFF:DateCreated", None),
)
_MODIFY_ORDER = (
    ("IFD0:ModifyDate", "ExifIFD:OffsetTime"),
    ("QuickTime:ModifyDate", None),
    ("XMP-xmp:ModifyDate", None),
    ("PDF:ModifyDate", None),
)


def source_moment(num: dict, which: str) -> Moment | None:
    """Bester Zeitpunkt der Quelle; Zone wenn möglich aus GPS-Zeit oder QuickTime-UTC abgeleitet."""
    order = _CREATE_ORDER if which == "create" else _MODIFY_ORDER
    m: Moment | None = None
    for key, off_key in order:
        m = Moment.from_value(num.get(key), key)
        if m:
            if m.offset is None and off_key and not empty(num.get(off_key)):
                p = parse_date(f"2000:01:01 00:00:00{num[off_key]}")
                if p and p[1] is not None:
                    m = Moment(m.local, p[1], False, key)
            break
    if m is None:
        if which == "create" and not empty(num.get("IPTC:DateCreated")):
            m = Moment.from_value(f"{num['IPTC:DateCreated']} {num.get('IPTC:TimeCreated') or '00:00:00'}",
                                  "IPTC:DateCreated")
        if m is None:
            return None
    if m.offset is None:  # Ortszeit ohne Zone: Zone aus einem echten UTC-Zeitpunkt ableiten
        for ref_key in ("Composite:GPSDateTime", "QuickTime:CreateDate"):
            ref = Moment.from_value(num.get(ref_key), ref_key)
            if ref and ref.offset is not None:
                off = derive_offset(m.local, ref.utc())
                if off is not None:
                    return Moment(m.local, off, False, m.origin)
    return m


# --- Gelesene Datei --------------------------------------------------------------------------------


@dataclass
class Side:
    path: Path
    kind: FileKind
    za: str | None
    num: dict = field(default_factory=dict)  # ExifTool -n (Rohwerte)
    disp: dict = field(default_factory=dict)  # ExifTool lesbar
    fs: filetimes.FileTimes | None = None
    makernotes: bool = False
    error: str = ""

    @property
    def name(self) -> str:
        return self.path.name


def read_side(path: Path, et: ExifTool, *, check_makernotes: bool = False) -> Side:
    fs = filetimes.read(path)  # als Allererstes: jedes Lesen (auch die Typerkennung) kann die Zugriffszeit ändern
    kind = detect(path)
    side = Side(path, kind, F.zielart(kind.kind), fs=fs)
    try:
        side.num = et.read(path, args=READ_ARGS, numeric=True)
        side.disp = et.read(path, args=READ_ARGS)
    except ExifToolError as e:
        side.error = str(e)
    if check_makernotes and side.za == "exif" and not side.error:
        side.makernotes = has_makernotes(path, et)
    return side


def has_makernotes(path: Path, et: ExifTool) -> bool:
    res = et.execute("-j", "-G0", "-fast", "-MakerNotes:all", os.fspath(path.absolute()))
    return '"MakerNotes:' in res.stdout


def lookup(data: dict, spec: str) -> tuple[str, Any] | None:
    """Erster nicht leerer Wert für "Gruppe:Tag" (genau) oder "Tag" (beliebige Gruppe)."""
    if ":" in spec:
        v = data.get(spec)
        return (spec, v) if not empty(v) else None
    for k, v in data.items():
        g, _, t = k.partition(":")
        if g in SKIP_GROUPS or " (" in t or t != spec:
            continue
        if not empty(v):
            return k, v
    return None


def target_keys(data: dict, tag: str) -> list[str]:
    """Schlüssel, unter denen ein geschriebenes Tag im Ziel wieder auftaucht (ohne Gruppe: alle Spuren)."""
    if tag.startswith("ID3:"):  # eigener ID3-Schreiber: Gruppe je nach Version (ID3v2_3, ID3v2_4)
        name = tag[4:]
        return [k for k in data if k.partition(":")[0].startswith("ID3v2") and k.partition(":")[2] == name]
    if ":" in tag:
        return [tag] if tag in data else []
    return [k for k in data if k.partition(":")[0].startswith("Track") and k.partition(":")[2] == tag]


def show(value: Any, limit: int = 160) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        s = ", ".join(str(v) for v in value)
    else:
        s = str(value)
    s = fmt.date(s) if parse_date(s) and len(s) < 40 else s
    s = " ".join(s.split())
    return s if len(s) <= limit else s[: limit - 1] + "…"


def show_ns(ns: int | None) -> str:
    if ns is None:
        return ""
    return dt.datetime.fromtimestamp(ns / filetimes.NS).strftime("%d.%m.%Y %H:%M:%S")


# --- Feldliste ----------------------------------------------------------------------------------------


@dataclass
class Action:
    target: str  # Ziel-Tag (ohne Gruppe = alle Spuren)
    conv: str
    source_key: str = ""  # Quell-Tag (bei copy: woraus kopiert wird)
    value: str = ""  # ausdrücklich geschriebener Wert
    numeric: bool = False  # als Rohwert schreiben (-TAG#=)
    expect: Any = None  # Sollwert für die Nachprüfung
    source_text: str = ""
    target_text: str = ""
    selected: bool = True
    status: str = ""  # "", "ok", "fail"
    reason: str = ""

    def to_dict(self) -> dict:
        return {k: getattr(self, k) for k in ("target", "conv", "source_key", "value", "source_text",
                                              "target_text", "selected", "status", "reason")}


@dataclass
class Row:
    key: str
    group: str
    label: str
    note: str = ""
    risk: str = ""
    available: bool = False
    writable: bool = False
    reason: str = ""
    selected: bool = False
    source_text: str = ""
    target_text: str = ""
    target_before: str = ""
    actions: list[Action] = field(default_factory=list)
    status: str = ""  # "", "ok", "partial", "fail"
    result: str = ""
    # nur Dateidaten
    fs_which: str = ""
    fs_mode: str = ""  # "quelle" | "aufnahme"
    fs_value: int | None = None
    fs_suggest: str = ""
    clears: bool = False  # Gruppe ist in der Quelle leer; die Werte im Ziel werden gelöscht („auch leere Felder“)
    after_text: str = ""  # Ergebnis als Ganzes (z. B. Ort als Koordinaten statt Einzelwerten); nur intern

    @property
    def usable(self) -> bool:
        return self.available and self.writable

    def to_dict(self) -> dict:
        d = {k: getattr(self, k) for k in ("key", "group", "label", "note", "risk", "available", "writable",
                                           "reason", "selected", "source_text", "target_text", "target_before", "status",
                                           "result", "fs_which", "fs_mode", "fs_suggest", "clears")}
        d["actions"] = [a.to_dict() for a in self.actions]
        return d


@dataclass
class TransferPlan:
    source: Side
    target: Side
    rows: list[Row] = field(default_factory=list)
    preset: str = "datum"
    hints: list[str] = field(default_factory=list)
    error: str = ""  # schwerer Fehler: nichts möglich
    create: Moment | None = None
    clear_empty: bool = False  # in der Quelle leere Gruppen im Ziel löschen

    def row(self, key: str) -> Row | None:
        return next((r for r in self.rows if r.key == key), None)

    def selected_actions(self) -> list[Action]:
        return [a for r in self.rows if r.selected and r.usable and not r.fs_which for a in r.actions if a.selected]

    def selected_fs(self) -> list[Row]:
        return [r for r in self.rows if r.selected and r.usable and r.fs_which]


_writable_names: frozenset[str] | None = None


def writable_names(et: ExifTool) -> frozenset[str]:
    """Alle Tag-Namen, die ExifTool schreiben kann (ohne Gruppe; grober Filter für „Weitere Felder“)."""
    global _writable_names
    if _writable_names is None:
        out = et.execute("-listw").stdout
        _writable_names = frozenset(w for line in out.splitlines()[1:] for w in line.split())
    return _writable_names


def _gps(num: dict) -> tuple[float, float, float | None] | None:
    try:
        lat = float(num["Composite:GPSLatitude"])
        lon = float(num["Composite:GPSLongitude"])
    except (KeyError, TypeError, ValueError):
        return None
    alt = None
    if not empty(num.get("Composite:GPSAltitude")):
        try:
            # Composite:GPSAltitude ist bei EXIF schon vorzeichenbehaftet, bei Keys/UserData nicht (dann gibt es
            # Composite:GPSAltitudeRef). Die Referenz „1“ heißt in jedem Fall: unter dem Meeresspiegel.
            alt = float(num["Composite:GPSAltitude"])
            ref = next((num[k] for k in ("Composite:GPSAltitudeRef", "GPS:GPSAltitudeRef", "XMP-exif:GPSAltitudeRef")
                        if not empty(num.get(k))), 0)
            if str(ref).strip() == "1":
                alt = -abs(alt)
        except (TypeError, ValueError):
            alt = None
    return lat, lon, alt


def gps_text(pos: tuple[float, float, float | None] | None) -> str:
    """Ort einheitlich für Quelle, Ziel und Ergebnis: „47.4588, 19.2739, 49.7 m“ (TB1d3)."""
    if not pos:
        return ""
    lat, lon, alt = pos
    return f"{_num(lat)}, {_num(lon)}" + (f", {_num(alt, 1)} m" if alt is not None else "")


def _num(x: float, digits: int = 7) -> str:
    s = f"{x:.{digits}f}".rstrip("0").rstrip(".")
    return s if s not in ("", "-0") else "0"


def _date_action(t: F.Target, src: Side, moments: dict[str, Moment | None]) -> Action | None:
    m: Moment | None = None
    origin = ""
    raw_offset: str | None = None
    for spec in t.sources:
        hit = lookup(src.num, spec)
        if hit:
            origin = hit[0]
            if t.conv == "offset":
                raw_offset = str(hit[1]).strip()
            else:
                m = Moment.from_value(hit[1], hit[0])
            break
    if t.conv == "offset":
        if raw_offset:
            return Action(t.tag, t.conv, origin, raw_offset, expect=raw_offset, source_text=raw_offset)
        fb = moments.get(t.moment) if t.fallback else None
        if fb and fb.offset is not None and not fb.assumed:
            return Action(t.tag, t.conv, fb.origin, fb.offset_str(), expect=fb.offset_str(),
                          source_text=fb.offset_str())
        return None
    if m is None and t.fallback:
        m = moments.get(t.moment)
        origin = m.origin if m else ""
    if m is None:
        return None
    if t.conv == "utc":
        m = m.with_zone()
        val = m.zoned_str()
    elif t.conv == "keys":
        if m.offset is None or m.assumed:
            return None  # Apple-Ortszeit nur mit echter Zone
        val = m.zoned_str()
    elif t.conv == "zoned":
        val = m.zoned_str() if m.offset is not None and not m.assumed else m.local_str()
    elif t.conv == "isodate":
        val = m.local.strftime("%Y-%m-%dT%H:%M:%S")
    elif t.conv == "riffdate":
        val = m.local.strftime("%Y-%m-%d %H:%M:%S")
    else:  # local
        val = m.local_str()
    return Action(t.tag, t.conv, origin, val, expect=m, source_text=m.show())


def _gps_action(t: F.Target, pos: tuple[float, float, float | None]) -> Action | None:
    lat, lon, alt = pos
    c = t.conv
    if c == "gps_coords":
        val = f"{_num(lat)}, {_num(lon)}" + (f", {_num(alt, 2)}" if alt is not None else "")
        return Action(t.tag, c, "Composite:GPSPosition", val, expect=pos, source_text=val)
    if c in ("gps_lat", "xmp_lat"):
        v = lat if c == "xmp_lat" else abs(lat)
        return Action(t.tag, c, "Composite:GPSLatitude", _num(v), numeric=c == "gps_lat", expect=v,
                      source_text=_num(lat))
    if c in ("gps_lon", "xmp_lon"):
        v = lon if c == "xmp_lon" else abs(lon)
        return Action(t.tag, c, "Composite:GPSLongitude", _num(v), numeric=c == "gps_lon", expect=v,
                      source_text=_num(lon))
    if c == "gps_latref":
        v = "N" if lat >= 0 else "S"
        return Action(t.tag, c, "Composite:GPSLatitude", v, numeric=True, expect=v, source_text=v)
    if c == "gps_lonref":
        v = "E" if lon >= 0 else "W"
        return Action(t.tag, c, "Composite:GPSLongitude", v, numeric=True, expect=v, source_text=v)
    if alt is None:
        return None
    if c in ("gps_alt", "xmp_alt"):
        return Action(t.tag, c, "Composite:GPSAltitude", _num(abs(alt), 2), numeric=True, expect=abs(alt),
                      source_text=f"{_num(alt, 1)} m")
    if c == "gps_altref":
        v = "1" if alt < 0 else "0"
        return Action(t.tag, c, "Composite:GPSAltitude", v, numeric=True, expect=v, source_text=v)
    return None


def _copy_action(t: F.Target, src: Side) -> Action | None:
    for spec in t.sources or (t.tag,):
        hit = lookup(src.num, spec)
        if hit:
            return Action(t.tag, "copy", hit[0], expect=hit[1], source_text=show(src.disp.get(hit[0], hit[1])))
    return None


def _target_text(tgt: Side, tag: str) -> str:
    for k in target_keys(tgt.disp, tag):
        if not empty(tgt.disp[k]):
            return show(tgt.disp[k])
    return ""


def _group_rows(src: Side, tgt: Side, moments: dict[str, Moment | None], clear_empty: bool = False) -> list[Row]:
    rows: list[Row] = []
    pos = _gps(src.num)
    for g in F.GROUPS:
        row = Row(g.key, g.key, g.label, g.note, g.risk)
        targets = g.targets.get(tgt.za or "", ())
        if tgt.za is None:
            row.reason = f"{tgt.kind.label} kann keine Metadaten speichern (nur Dateidaten möglich)"
        elif not targets:
            row.reason = f"{tgt.kind.label} kann das nicht speichern"
        else:
            row.writable = True
        # Werte der Quelle auch dann ermitteln, wenn das Ziel sie nicht speichern kann (für die Anzeige)
        cand = targets or next(iter(g.targets.values()), ())
        for t in cand:
            if t.kinds is not None and tgt.kind.kind not in t.kinds:
                continue
            if t.conv in ("utc", "keys", "zoned", "local", "offset", "isodate", "riffdate"):
                a = _date_action(t, src, moments)
            elif t.conv.startswith(("gps_", "xmp_")):
                a = _gps_action(t, pos) if pos else None
            elif t.conv == "makernotes":
                a = Action(t.tag, t.conv, "MakerNotes", expect=True, source_text="vorhanden") \
                    if src.makernotes else None
            else:
                a = _copy_action(t, src)
            if a:
                a.target_text = _target_text(tgt, t.tag) if targets else ""
                if t.conv == "makernotes" and targets:
                    a.target_text = "vorhanden" if tgt.makernotes else ""
                row.actions.append(a)
        if g.key == "ort" and row.actions and targets and tgt.za in ("qt", "exif", "xmp", "pdf"):
            row.actions += _stale_location(tgt, {a.target for a in row.actions}, pos)
        if clear_empty and not row.actions and targets and not tgt.error:
            row.actions = _clear_actions(g.key, targets, tgt)
            row.clears = bool(row.actions)
        row.available = bool(row.actions)
        if g.key == "geraet":
            # gleiche Einstufung wie in „Anzeigen“: Hersteller/Modell ist grob, erst die Seriennummer verrät viel
            row.risk = RISK_WARN if any("Serial" in a.target for a in row.actions) else RISK_INFO
        if not row.available and row.writable:
            row.reason = "in der Quelle nicht vorhanden"
        if not targets:
            row.actions = [Action(a.target, a.conv, a.source_key, source_text=a.source_text, selected=False)
                           for a in row.actions]
        moment = moments.get({"aufnahmedatum": "create", "aenderungsdatum": "modify"}.get(g.key, ""))
        if moment and row.actions:
            # Ziel braucht UTC (QuickTime), Quelle hat keine Zone: angenommene Zone sichtbar machen
            needs_utc = moment.offset is None and any(a.conv == "utc" for a in row.actions)
            row.source_text = (moment.with_zone() if needs_utc else moment).show()
        else:
            row.source_text = _summary(row.actions, "source_text")
        row.target_text = _summary(row.actions, "target_text")
        if g.key == "ort":  # als Koordinaten statt „47.4588 · N · 19.2739 · E · …“ bzw. ExifTools Grad-Schreibweise
            row.source_text = gps_text(pos) or row.source_text
            row.target_text = gps_text(_gps(tgt.num)) if row.target_text else ""
        if g.key == "aufnahmedatum":
            _note_two_moments(row)
        rows.append(row)
    return rows


_LOCATION_TAG = re.compile(r"^(GPS(Latitude|Longitude|Altitude|Coordinates|Position)(Ref)?|LocationInformation)$")


def _positions(num: dict) -> list[tuple[float, float]]:
    """Alle Orte, die im Ziel stehen: Sammelwert von ExifTool, 3GPP ``loci``, ISO-6709-Koordinaten."""
    out = []
    if p := _gps(num):
        out.append((p[0], p[1]))
    for k, v in num.items():
        tag = k.partition(":")[2]
        if k.startswith(SKIP_GROUPS) or empty(v):
            continue
        if tag == "LocationInformation":
            m = re.search(r"Lat=(-?[\d.]+)\s+Lon=(-?[\d.]+)", str(v))
        elif tag in ("GPSCoordinates", "GPSPosition"):
            m = re.match(r"\s*(-?[\d.]+)[,\s]+(-?[\d.]+)", str(v))
        else:
            continue
        if m:
            out.append((float(m.group(1)), float(m.group(2))))
    return out


def _stale_location(tgt: Side, written: set[str], pos: tuple[float, float, float | None]) -> list[Action]:
    """Andere Ortsangaben, die schon im Ziel stehen und **abweichen** (z. B. 3GPP ``loci`` von ffmpeg), mit dem neuen
    Ort entfernen. Sonst hätte das Ziel zwei verschiedene Orte, und ExifTool (und viele Programme) zeigen den alten
    (TB1d3). Steht dort schon derselbe Ort (HandBrake übernimmt ``loci`` aus der Quelle), bleibt alles."""
    if all(abs(a - pos[0]) < 1e-4 and abs(b - pos[1]) < 1e-4 for a, b in _positions(tgt.num)):
        return []
    out = []
    for k, v in tgt.num.items():
        g, _, tag = k.partition(":")
        if g in SKIP_GROUPS or " (" in tag or empty(v) or not _LOCATION_TAG.match(tag):
            continue
        if k in written or any(k in target_keys(tgt.num, w) for w in written):
            continue
        out.append(Action(k, "delete", "", "", source_text="(alter Ort im Ziel wird entfernt)",
                          target_text=show(tgt.disp.get(k, v))))
    return out


CLEAR_TEXT = "(in der Quelle leer)"


def _clear_actions(group: str, targets: tuple[F.Target, ...], tgt: Side) -> list[Action]:
    """„Auch leere Felder im Ziel löschen“: Die Quelle hat für diese Gruppe nichts, das Ziel schon (z. B. einen alten
    Ort). Jedes Ziel-Tag mit Wert wird gelöscht; beim Ort auch alle anderen Ortsangaben (3GPP ``loci`` usw.)."""
    out: list[Action] = []
    for t in targets:
        if t.kinds is not None and tgt.kind.kind not in t.kinds:
            continue
        if t.conv == "makernotes":
            if tgt.makernotes:
                out.append(Action("MakerNotes:All", "delete", source_text=CLEAR_TEXT, target_text="vorhanden"))
            continue
        text = _target_text(tgt, t.tag)
        if text and all(a.target != t.tag for a in out):
            out.append(Action(t.tag, "delete", source_text=CLEAR_TEXT, target_text=text))
    if group == "ort" and tgt.za in ("qt", "exif", "xmp", "pdf"):
        covered = {k for a in out for k in target_keys(tgt.num, a.target)}
        for k, v in tgt.num.items():
            g, _, tag = k.partition(":")
            if g in SKIP_GROUPS or " (" in tag or empty(v) or not _LOCATION_TAG.match(tag) or k in covered:
                continue
            out.append(Action(k, "delete", source_text=CLEAR_TEXT, target_text=show(tgt.disp.get(k, v))))
    return out


def _note_two_moments(row: Row) -> None:
    """iPhone-Videos: QuickTime-Zeit (oft Export/Bearbeitung) und Keys/XMP (Aufnahme) weichen ab. Beide werden 1:1
    übernommen; die Zeile zeigt aber nur einen Wert → erklären (TB1d3)."""
    seen: list[Moment] = []
    for a in row.actions:
        m = a.expect if isinstance(a.expect, Moment) else None
        if m and m.utc() is not None and not any(abs((m.utc() - x.utc()).total_seconds()) < 60 for x in seen):
            seen.append(m)
    if len(seen) > 1:
        row.note = (f"{row.note}. Die Quelle enthält {len(seen)} verschiedene Zeitpunkte ("
                    + ", ".join(x.show() for x in seen[:3]) + "), z. B. Aufnahme und späteren Export. "
                    "Jeder Eintrag wird so übernommen, wie er in der Quelle steht (aufklappen zeigt alle).")


def _summary(actions: list[Action], attr: str) -> str:
    seen: list[str] = []
    for a in actions:
        v = getattr(a, attr)
        if v and v not in seen:
            seen.append(v)
    s = " · ".join(seen)
    return s if len(s) <= 80 else s[:79] + "…"


def _rest_rows(src: Side, tgt: Side, used: set[str], et: ExifTool) -> list[Row]:
    if tgt.za is None:
        return []
    prefixes = F.WRITABLE_GROUPS[tgt.za]
    names = writable_names(et)
    rows: list[Row] = []
    for key, value in src.num.items():
        group, _, tag = key.partition(":")
        if not tag or " (" in tag or empty(value) or key in used:
            continue
        if not any(group == p or (p.endswith("-") and group.startswith(p)) for p in prefixes):
            continue
        if group == "IPTC" and tgt.kind.kind not in F.IPTC_KINDS:
            continue
        if F.is_excluded(group, tag) or tag not in names:
            continue
        a = Action(key, "copy", key, expect=value, source_text=show(src.disp.get(key, value)),
                   target_text=_target_text(tgt, key))
        rows.append(Row(f"{F.REST_GROUP}:{key}", F.REST_GROUP, key, risk="", available=True, writable=True,
                        source_text=a.source_text, target_text=a.target_text, actions=[a]))
    return rows


def _fs_rows(src: Side, tgt: Side, create: Moment | None, fs_mode: str) -> list[Row]:
    rows = []
    for key, label, which in F.FS_FIELDS:
        sval = getattr(src.fs, which) if src.fs else None
        tval = getattr(tgt.fs, which) if tgt.fs else None
        row = Row(key, F.FS_GROUP, f"Datei: {label}", "Dateisystem (Explorer/Finder)", "", available=sval is not None,
                  writable=True, fs_which=which)
        if which == "created" and not filetimes.can_set_created():
            row.writable = False
            row.reason = "Erstelldatum lässt sich auf diesem System nicht setzen"
        if sval is None:
            row.reason = "von diesem System nicht geliefert"
        mode = "aufnahme" if fs_mode == "aufnahme" and create else "quelle"
        row.fs_mode = mode
        row.fs_value = create.epoch_ns() if (mode == "aufnahme" and create) else sval
        row.source_text = show_ns(row.fs_value) + (" (= Aufnahmedatum)" if mode == "aufnahme" else "")
        row.target_text = show_ns(tval)
        if create and sval is not None and which in ("created", "modified") and mode == "quelle":
            days = (sval - create.epoch_ns()) / DAY_NS
            if days > 1:
                row.fs_suggest = (f"liegt {fmt.num(days, 0)} Tage nach der Aufnahme (vermutlich Kopierzeitpunkt); "
                                  f"Vorschlag: = Aufnahmedatum ({create.show()})")
        rows.append(row)
    return rows


def _hints(src: Side, tgt: Side) -> list[str]:
    out: list[str] = []
    d1, d2 = (_float(s.num.get("QuickTime:Duration") or s.num.get("Composite:Duration")) for s in (src, tgt))
    if d1 and d2 and abs(d1 - d2) > 1:
        out.append(f"Die Dauer weicht ab ({fmt.duration(d1)} ↔ {fmt.duration(d2)}). Passen die beiden Dateien "
                   "zusammen?")
    r1, r2 = _ratio(src.num), _ratio(tgt.num)
    if r1 and r2 and abs(r1 - r2) / r1 > 0.02 and abs(1 / r1 - r2) / r2 > 0.02:
        out.append("Das Seitenverhältnis weicht ab. Passen die beiden Dateien zusammen?")
    if src.fs and tgt.fs and tgt.fs.modified < src.fs.modified - DAY_NS:
        out.append("Das Ziel ist älter als die Quelle. Quelle und Ziel vertauscht?")
    if src.kind.family in ("video", "audio") and tgt.kind.family == "image" or \
            src.kind.family == "image" and tgt.kind.family in ("video", "audio"):
        out.append("Quelle und Ziel sind verschiedene Medienarten; es werden nur passende Gruppen übertragen.")
    return out


def _float(v: Any) -> float | None:
    try:
        return float(str(v).split()[0])
    except (TypeError, ValueError, IndexError):
        return None


def _ratio(num: dict) -> float | None:
    # Matroska: Anzeigegröße gilt (HandBrake speichert anamorph, z. B. 1080×1080 Pixel mit Anzeige 135:236)
    w, h = _float(num.get("Track1:DisplayWidth")), _float(num.get("Track1:DisplayHeight"))
    if w and h:
        return w / h
    w = _float(num.get("File:ImageWidth") or num.get("QuickTime:ImageWidth") or num.get("Track1:ImageWidth"))
    h = _float(num.get("File:ImageHeight") or num.get("QuickTime:ImageHeight") or num.get("Track1:ImageHeight"))
    return w / h if w and h else None


def build_plan(
    source: str | os.PathLike[str],
    target: str | os.PathLike[str],
    *,
    preset: str | None = "datum",
    tags: list[str] | None = None,
    fs_mode: str = "quelle",
    clear_empty: bool = False,
    et: ExifTool | None = None,
    sides: tuple[Side, Side] | None = None,
) -> TransferPlan:
    """``sides``: Quelle und Ziel sind schon gelesen (Vorschau vieler Ziele)."""
    et = et or shared()
    sp, tp = Path(source).absolute(), Path(target).absolute()
    for p, what in ((sp, "Quelle"), (tp, "Ziel")):
        if not p.is_file():
            kind = FileKind("unknown", "unknown", "Unbekannt")
            return TransferPlan(Side(sp, kind, None), Side(tp, kind, None), error=f"{what} nicht gefunden: {p}")
    if os.path.samefile(sp, tp):
        kind = detect(sp)
        return TransferPlan(Side(sp, kind, None), Side(tp, kind, None),
                            error="Quelle und Ziel sind dieselbe Datei.")
    if sides:
        src, tgt = sides
    else:
        tgt = read_side(tp, et, check_makernotes=True)
        src = read_side(sp, et, check_makernotes=tgt.za == "exif")
    create, modify = source_moment(src.num, "create"), source_moment(src.num, "modify")
    plan = TransferPlan(src, tgt, preset=preset or "eigene", create=create, clear_empty=clear_empty)
    groups = _group_rows(src, tgt, {"create": create, "modify": modify}, clear_empty)
    used = {a.source_key for r in groups for a in r.actions} | {a.target for r in groups for a in r.actions}
    for g in F.GROUPS:
        used |= {t.tag for ts in g.targets.values() for t in ts} | {s for ts in g.targets.values() for t in ts
                                                                    for s in t.sources if ":" in s}
    plan.rows = _fs_rows(src, tgt, create, fs_mode) + groups + _rest_rows(src, tgt, used, et)
    plan.hints = _hints(src, tgt)
    for r in plan.rows:
        r.target_before = r.target_text
    if src.error:
        plan.hints.insert(0, f"Die Quelle ließ sich nicht vollständig lesen: {src.error}")
    if tgt.error:
        plan.hints.insert(0, f"Das Ziel ließ sich nicht lesen: {tgt.error} (nur Dateidaten möglich)")
        for r in plan.rows:
            if not r.fs_which:
                r.writable, r.reason = False, "Ziel nicht lesbar"
    select(plan, preset, tags)
    return plan


def select(plan: TransferPlan, preset: str | None, tags: list[str] | None = None) -> None:
    """Auswahl setzen: Schnellauswahl und/oder Gruppen-/Tag-Namen (``aufnahmedatum``, ``Keys:CreationDate``)."""
    groups = set(F.PRESETS.get(preset or "", ()))
    raw: set[str] = set()
    for t in tags or ():
        t = t.strip()
        if not t:
            continue
        if t in F.GROUP_BY_KEY or t in (F.FS_GROUP, F.REST_GROUP) or any(t == k for k, _, _ in F.FS_FIELDS):
            groups.add(t)
        else:
            raw.add(t.lower())
    plan.preset = preset if preset and not tags else "eigene"
    for r in plan.rows:
        by_group = r.group in groups or r.key in groups
        hits = [a for a in r.actions if a.target.lower() in raw or r.key.lower() in raw
                or r.key.lower() == f"{F.REST_GROUP}:{a.target}".lower()]
        r.selected = r.usable and (by_group or bool(hits))
        for a in r.actions:
            a.selected = r.usable and (by_group or a in hits)


def set_fs_mode(plan: TransferPlan, key: str, mode: str) -> None:
    """Dateidaten einer Zeile aus der Quelle (``quelle``) oder dem Aufnahmedatum (``aufnahme``) nehmen."""
    r = plan.row(key)
    if not r or not r.fs_which:
        return
    if mode == "aufnahme" and plan.create:
        r.fs_mode, r.fs_value = "aufnahme", plan.create.epoch_ns()
        r.source_text = show_ns(r.fs_value) + " (= Aufnahmedatum)"
        r.fs_suggest = ""
    else:
        val = getattr(plan.source.fs, r.fs_which) if plan.source.fs else None
        r.fs_mode, r.fs_value, r.source_text = "quelle", val, show_ns(val)
