"""Datum und Ort von Hand ändern und Angaben aus einem Google-Fotos-Export eintragen (PLAN-UEBERTRAGEN.md Abschnitt 18).

Beides baut eine Feldliste wie ``build_plan``, nur ohne Quelldatei: die Werte kommen aus der Eingabe bzw. aus der
JSON-Datei neben dem Foto (``takeout``). Geschrieben und nachgeprüft wird wie beim Übertragen (``apply_plan``).
"""

from __future__ import annotations

import datetime as dt
import math
import re
from dataclasses import dataclass, replace
from pathlib import Path

from ..core import filetimes
from ..core.detect import FileKind
from ..core.exiftool import ExifTool, shared
from ..inspect.special import empty
from . import fields as F
from .plan import (Action, Moment, Row, Side, TransferPlan, _fs_rows, _gps, _group_rows, _summary, _target_text,
                   gps_text, read_side, show, show_ns, source_moment, target_keys)
from .takeout import Sidecar

INPUT = "Eingabe"
Position = tuple[float, float, float | None]
SAME = 2  # Sekunden: Änderungsdatum gleich Aufnahmedatum = seit der Aufnahme nicht bearbeitet


@dataclass(frozen=True)
class Change:
    """Was sich ändern soll; ``None`` = bleibt."""

    date: Moment | None = None  # fester Zeitpunkt (mit Zone)
    shift: dt.timedelta | None = None  # Aufnahmedatum verschieben (falsch gestellte Uhr)
    place: Position | None = None
    file_times: bool = True  # „Erstellt“/„Geändert“ der Datei = Aufnahmedatum

    @property
    def nothing(self) -> bool:
        return self.date is None and not self.shift and self.place is None


# --- Eingaben lesen -----------------------------------------------------------------------------------------------


def parse_shift(text: str) -> dt.timedelta:
    """„+1:30“, „-2h“, „1d 3h 5m“, „-0:45:30“. ``ValueError`` bei Unverständlichem."""
    s = text.strip().lower().replace("−", "-")
    sign = -1 if s.startswith("-") else 1
    s = s.lstrip("+-").strip()
    if m := re.fullmatch(r"(\d{1,6}):(\d{1,2})(?::(\d{1,2}))?", s):
        d = dt.timedelta(hours=int(m[1]), minutes=int(m[2]), seconds=int(m[3] or 0))
    elif m := re.fullmatch(r"(?:(\d{1,5})\s*(?:d|t|tage?))?\s*(?:(\d{1,6})\s*(?:h|std))?\s*(?:(\d{1,7})\s*(?:m|min))?\s*"
                           r"(?:(\d{1,8})\s*(?:s|sek))?", s):
        if not any(m.groups()):
            raise ValueError("Verschiebung nicht verstanden (z. B. +1:30 oder -1d 2h)")
        d = dt.timedelta(days=int(m[1] or 0), hours=int(m[2] or 0), minutes=int(m[3] or 0), seconds=int(m[4] or 0))
    else:
        raise ValueError("Verschiebung nicht verstanden (z. B. +1:30 oder -1d 2h)")
    return sign * d


def parse_zone(text: str) -> dt.timedelta | None:
    """„+02:00“, „-5“, „Z“; leer = Zeitzone dieses Rechners an dem Tag."""
    s = text.strip().replace("−", "-").upper().removeprefix("UTC").strip()
    if not s:
        return None if not text.strip() else dt.timedelta(0)
    if s == "Z":
        return dt.timedelta(0)
    m = re.fullmatch(r"([+-])(\d{1,2})(?::?(\d{2}))?", s)
    off = dt.timedelta(hours=int(m[2]), minutes=int(m[3] or 0)) if m else None
    if off is None or off > dt.timedelta(hours=14):
        raise ValueError("Zeitzone nicht verstanden (z. B. +02:00)")
    return -off if m[1] == "-" else off


def parse_when(text: str, zone: str = "") -> Moment:
    """„2024-05-06 14:30“ oder „06.05.2024 14:30:10“ (auch mit ``T``); Zone eigens."""
    s = text.strip().replace("T", " ")
    for f in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M"):
        try:
            local = dt.datetime.strptime(s, f)
            break
        except ValueError:
            continue
    else:
        raise ValueError("Datum nicht verstanden (z. B. 2024-05-06 14:30)")
    if not 1900 <= local.year <= 2100:
        raise ValueError("Datum liegt außerhalb von 1900 bis 2100")
    # ohne Angabe gilt die Zeitzone dieses Rechners; sie steht so in der Oberfläche, ist also nicht nur angenommen
    off = parse_zone(zone)
    return Moment(local, off if off is not None else Moment(local, None).with_zone().offset, False, INPUT)


_DMS = r"(\d{1,3}(?:[.,]\d+)?)\s*°\s*(?:(\d{1,2}(?:[.,]\d+)?)\s*['′’]\s*)?(?:(\d{1,2}(?:[.,]\d+)?)\s*(?:\"|″|”|''|′′)\s*)?"


def parse_place(text: str) -> Position:
    """„47.1371, 19.5754“, „47,1371 19,5754“, „47°8'14\\"N 19°34'31\\"E“ oder ein Link aus Google Maps, Apple Karten oder
    OpenStreetMap (nur gelesen, nicht geöffnet)."""
    s = text.strip()
    num = r"([-+−]?\d{1,3}(?:\.\d+)?)"
    alt: float | None = None
    if "://" in s:
        m = (re.search(rf"!3d{num}!4d{num}", s)  # Google: der markierte Ort (steht hinter dem Kartenausschnitt)
             or re.search(rf"[?&](?:q|ll|query|destination|daddr|coordinate)=(?:loc:)?{num}(?:,|%2C)\s*(?:\+|%20)?{num}", s, re.I)
             or re.search(rf"[?&]mlat={num}&mlon={num}", s) or re.search(rf"@{num},{num}", s)
             or re.search(rf"#map=[\d.]+/{num}/{num}", s))
        if not m:
            raise ValueError("Im Link stehen keine Koordinaten")
        lat, lon = m[1], m[2]
    elif m := re.fullmatch(rf"{_DMS}([NSns])[\s,;]*{_DMS}([EOWeow])", s):
        def deg(d, mi, se, neg):
            v = sum(float((x or "0").replace(",", ".")) / q for x, q in ((d, 1), (mi, 60), (se, 3600)))
            return -v if neg else v

        lat, lon = deg(*m.group(1, 2, 3), m[4] in "Ss"), deg(*m.group(5, 6, 7), m[8] in "Ww")
    elif m := re.fullmatch(rf"{num}[\s,;]+{num}(?:[\s,;]+([-+−]?\d{{1,5}}(?:\.\d+)?)\s*m?)?", s):
        lat, lon = m[1], m[2]
        alt = float(m[3].replace("−", "-")) if m[3] else None
    elif m := re.fullmatch(r"([-+−]?\d{1,3},\d+)[\s;]+([-+−]?\d{1,3},\d+)", s):  # deutsches Komma
        lat, lon = m[1].replace(",", "."), m[2].replace(",", ".")
    else:
        raise ValueError("Ort nicht verstanden (z. B. 47.1371, 19.5754)")
    lat, lon = (float(str(x).replace("−", "-")) for x in (lat, lon))
    if not (math.isfinite(lat) and abs(lat) <= 90 and abs(lon) <= 180):
        raise ValueError("Koordinaten liegen außerhalb des gültigen Bereichs")
    return lat, lon, alt


# --- Feldlisten -----------------------------------------------------------------------------------------------------


def _side(num: dict, name: str = INPUT) -> Side:
    return Side(Path(name), FileKind("eingabe", "unknown", INPUT), None, num=num, disp=num)


def _start(path: str | Path, et: ExifTool | None, side: Side | None = None) -> tuple[Side, TransferPlan]:
    p = Path(path).absolute()
    if not p.is_file():
        side = Side(p, FileKind("unknown", "unknown", "Unbekannter Dateityp"), None)
        return side, TransferPlan(_side({}), side, error=f"Datei nicht gefunden: {p}")
    tgt = replace(side) if side else read_side(p, et or shared())
    plan = TransferPlan(_side({}), tgt, preset="eigene")
    if tgt.error and tgt.za:
        plan.hints.append(f"Die Datei ließ sich nicht lesen: {tgt.error} (nur Dateidaten möglich)")
        tgt.za = None
    return tgt, plan


def _finish(plan: TransferPlan, rows: list[Row], create: Moment | None, file_times: bool) -> TransferPlan:
    plan.create = create
    if file_times and create:
        rows = [r for r in _fs_rows(_with_fs(plan), plan.target, create, "aufnahme") if r.fs_which != "accessed"] + rows
    for r in rows:
        r.selected = r.usable
        r.target_before = r.target_text
        for a in r.actions:
            a.selected = r.usable
    plan.rows = rows
    return plan


def _with_fs(plan: TransferPlan) -> Side:
    return replace(plan.source, fs=plan.target.fs)  # nur damit die Zeilen als „vorhanden“ gelten; Wert = Aufnahmedatum


_IPTC_PAIRS = (("IPTC:DateCreated", "IPTC:TimeCreated"), ("IPTC:DigitalCreationDate", "IPTC:DigitalCreationTime"))
_DATE_CONV = ("utc", "keys", "zoned", "local", "isodate", "riffdate")


def _format(m: Moment, conv: str) -> str:
    if conv in ("utc", "keys"):
        return m.with_zone().zoned_str()
    if conv == "zoned":
        return m.zoned_str() if m.offset is not None else m.local_str()
    if conv in ("isodate", "riffdate"):
        return m.local.strftime("%Y-%m-%dT%H:%M:%S" if conv == "isodate" else "%Y-%m-%d %H:%M:%S")
    return m.local_str()


def _iptc_actions(tgt: Side, new) -> list[Action]:
    """IPTC trennt Tag und Uhrzeit. ``new``: alter → neuer Zeitpunkt."""
    out: list[Action] = []
    for day, clock in _IPTC_PAIRS:
        if empty(tgt.num.get(day)):
            continue
        old = Moment.from_value(f"{tgt.num[day]} {tgt.num.get(clock) or '00:00:00'}", day)
        m = new(old) if old else None
        if not m:
            continue
        out.append(Action(day, "text", INPUT, m.local.strftime("%Y:%m:%d"), expect=m.local.strftime("%Y:%m:%d"),
                          source_text=m.show(), target_text=_target_text(tgt, day)))
        if not empty(tgt.num.get(clock)):
            v = m.local.strftime("%H:%M:%S") + (m.offset_str() if m.offset is not None else "")
            out.append(Action(clock, "clock", INPUT, v, expect=v, source_text=m.show(), target_text=_target_text(tgt, clock)))
    return out


def _same_as_create(tgt: Side, create: Moment | None) -> bool:
    mod = source_moment(tgt.num, "modify")
    return bool(create and mod and abs((mod.local - create.local).total_seconds()) <= SAME)


def _date_rows(tgt: Side, new: Moment, old: Moment | None) -> list[Row]:
    """Alle Datumsfelder auf ``new``; das Änderungsdatum nur, wenn es bisher dasselbe war (unbearbeitet)."""
    both = _same_as_create(tgt, old)
    rows = [r for r in _group_rows(_side({}), tgt, {"create": new, "modify": new if both else None})
            if r.key in ("aufnahmedatum", "aenderungsdatum")]
    for r in rows:
        if r.key == "aenderungsdatum" and not both:
            continue
        if not r.writable:
            continue
        have = {a.target for a in r.actions}
        for t in F.GROUP_BY_KEY[r.key].targets.get(tgt.za or "", ()):
            # Felder, die sonst nur kopiert werden (XMP, Bruchteile von Sekunden): vorhandene alte Werte anpassen
            if t.conv != "copy" or t.tag in have or t.tag.startswith("IPTC:") or not (text := _target_text(tgt, t.tag)):
                continue
            if "SubSec" in t.tag:
                r.actions.append(Action(t.tag, "delete", source_text="wird entfernt", target_text=text))
            else:
                r.actions.append(Action(t.tag, "zoned", INPUT, new.zoned_str(), expect=new, source_text=new.show(), target_text=text))
        if r.key == "aufnahmedatum":
            r.actions += _iptc_actions(tgt, lambda _: new)
            # GPS-Uhrzeit (UTC) eines ganz anderen Tages widerspräche dem neuen Datum
            gps = Moment.from_value(tgt.num.get("Composite:GPSDateTime"), "Composite:GPSDateTime")
            if tgt.za == "exif" and gps and abs((gps.local - new.with_zone().utc()).total_seconds()) > 14 * 3600:
                r.actions += [Action(k, "delete", source_text="wird entfernt", target_text=_target_text(tgt, k))
                              for k in ("GPS:GPSDateStamp", "GPS:GPSTimeStamp") if not empty(tgt.num.get(k))]
        r.source_text, r.target_text = new.show(), old.show() if old else _summary(r.actions, "target_text")
        r.available = bool(r.actions)
    return [r for r in rows if r.key == "aufnahmedatum" or r.available]


def _shift_rows(tgt: Side, delta: dt.timedelta, old: Moment) -> list[Row]:
    """Jedes vorhandene Datumsfeld einzeln verschieben; nichts Neues anlegen, die Zone bleibt."""
    def moved(m: Moment) -> Moment:
        return replace(m, local=m.local + delta)

    rows = []
    for key in ("aufnahmedatum", "aenderungsdatum"):
        g = F.GROUP_BY_KEY[key]
        targets = g.targets.get(tgt.za or "", ())
        if key == "aenderungsdatum" and not _same_as_create(tgt, old):
            continue
        row = Row(g.key, g.key, g.label, g.note, g.risk, writable=bool(targets))
        for t in targets:
            if t.conv == "offset" or "SubSec" in t.tag or t.tag.startswith("IPTC:"):
                continue
            hit = next((k for k in target_keys(tgt.num, t.tag) if not empty(tgt.num[k])), None)
            m = Moment.from_value(tgt.num[hit], hit) if hit else None
            if m:
                n = moved(m)
                conv = t.conv if t.conv in _DATE_CONV else "zoned"
                row.actions.append(Action(t.tag, conv, hit, _format(n, conv), expect=n, source_text=n.show(),
                                          target_text=m.show()))
        if key == "aufnahmedatum":
            row.actions += _iptc_actions(tgt, moved)
        row.available = bool(row.actions)
        row.source_text, row.target_text = moved(old).show(), old.show()
        if not targets:
            row.reason = _cannot(tgt)
        elif not row.available:
            row.reason = "kein Aufnahmedatum in der Datei"
        rows.append(row)
    return rows


def _cannot(tgt: Side) -> str:
    return f"{tgt.kind.label} kann keine Metadaten speichern (nur Dateidaten möglich)" if tgt.za is None else \
        f"{tgt.kind.label} kann das nicht speichern"


# Messwerte, die zum alten Ort gehören
_GPS_EXTRAS = ("GPS:GPSHPositioningError", "GPS:GPSSpeed", "GPS:GPSSpeedRef", "GPS:GPSDestBearing", "GPS:GPSDestBearingRef")


def _place_rows(tgt: Side, pos: Position, plan: TransferPlan) -> list[Row]:
    num = {"Composite:GPSLatitude": pos[0], "Composite:GPSLongitude": pos[1]} | (
        {"Composite:GPSAltitude": pos[2]} if pos[2] is not None else {})
    row = next(r for r in _group_rows(_side(num), tgt, {"create": None, "modify": None}) if r.key == "ort")
    if row.usable:
        row.actions += [Action(k, "delete", source_text="wird entfernt", target_text=_target_text(tgt, k))
                        for k in _GPS_EXTRAS if not empty(tgt.num.get(k)) and all(a.target != k for a in row.actions)]
        names = [show(tgt.disp[k]) for k in ("XMP-photoshop:City", "IPTC:City", "XMP-iptcCore:Location", "IPTC:Sub-location",
                                             "Keys:LocationName", "XMP-photoshop:Country", "IPTC:Country-PrimaryLocationName")
                 if not empty(tgt.disp.get(k))]
        if names:
            plan.hints.append(f"Der Ortsname in der Datei bleibt und passt vielleicht nicht mehr: {', '.join(dict.fromkeys(names))}")
    row.source_text = gps_text(pos)
    return [row]


def edit_plan(path: str | Path, change: Change, *, et: ExifTool | None = None, side: Side | None = None) -> TransferPlan:
    """Feldliste für eine Datei; ändert noch nichts (danach ``apply_plan``). ``side``: schon gelesene Datei."""
    tgt, plan = _start(path, et, side)
    if plan.error:
        return plan
    old = source_moment(tgt.num, "create")
    create, rows = old, []
    if change.date:
        create = change.date
        rows += _date_rows(tgt, create, old)
    elif change.shift:
        if old is None:
            create = None
            row = Row("aufnahmedatum", "aufnahmedatum", F.GROUP_BY_KEY["aufnahmedatum"].label, writable=True,
                      reason=_cannot(tgt) if tgt.za is None else "kein Aufnahmedatum in der Datei")
            rows.append(row)
        else:
            rows += _shift_rows(tgt, change.shift, old)
            create = replace(old, local=old.local + change.shift)
    if change.place:
        rows += _place_rows(tgt, change.place, plan)
    return _finish(plan, rows, create, change.file_times)


def takeout_plan(path: str | Path, info: Sidecar, *, prefer: bool = False, et: ExifTool | None = None,
                 side: Side | None = None) -> TransferPlan:
    """Angaben aus Google Fotos eintragen, wo sie in der Datei fehlen. ``prefer``: auch ersetzen, wenn sie dort anders
    lauten (in Google Fotos von Hand berichtigt). Die Dateidaten werden immer auf den Aufnahmezeitpunkt gesetzt."""
    tgt, plan = _start(path, et, side)
    if plan.error:
        return plan
    old, rows = source_moment(tgt.num, "create"), []
    create = old
    if info.taken is not None:
        # Google kennt nur den Zeitpunkt (UTC). Die Ortszeit dazu gilt mit der Zeitzone dieses Rechners
        utc = dt.datetime(1970, 1, 1) + dt.timedelta(seconds=info.taken)
        off = _offset_at(utc)
        google = Moment(utc + off, off, True, "Google Fotos")
        differs = old is not None and abs((old.local - utc).total_seconds()) > 15 * 3600
        if old is None or (differs and prefer):
            rows += _date_rows(tgt, google, old)
            create = google
        elif differs:
            plan.hints.append(f"In Google Fotos steht ein anderes Datum: {google.show()}")
        fs = google if create is google or not differs else create
    else:
        fs = create
    have = _gps(tgt.num)
    if info.place:
        far = have is not None and max(abs(have[0] - info.place[0]), abs(have[1] - info.place[1])) > 0.001
        if have is None or (far and prefer):
            rows += _place_rows(tgt, info.place, plan)
        elif far:
            plan.hints.append(f"In Google Fotos steht ein anderer Ort: {gps_text(info.place)}")
    if info.description and tgt.za:
        num = {"XMP-dc:Description": info.description}
        row = next(r for r in _group_rows(_side(num), tgt, {"create": None, "modify": None}) if r.key == "beschreibung")
        if row.usable and not row.target_text:
            for a in row.actions:
                a.conv, a.value = "text", info.description
            rows.append(row)
    return _finish(plan, rows, fs, True)


def _offset_at(utc: dt.datetime) -> dt.timedelta:
    try:
        return utc.replace(tzinfo=dt.timezone.utc).astimezone().utcoffset() or dt.timedelta(0)
    except (OverflowError, OSError, ValueError):
        return dt.timedelta(0)


# --- Vorschau in Listen -------------------------------------------------------------------------------------------------


def overview(plan: TransferPlan) -> dict:
    """Kurzfassung einer Feldliste für die Tabelle: vorher/nachher je Datum, Ort, Beschreibung und Dateidatum."""
    def cell(key: str) -> dict | None:
        r = plan.row(key)
        return r and {"before": r.target_before, "after": ("" if r.clears else r.source_text) if r.usable and r.selected else None, "reason": r.reason,
                      "clears": r.clears and r.selected, "status": r.status, "result": r.result}

    fs = plan.row("datei_geaendert")
    old = source_moment(plan.target.num, "create")
    return {"path": str(plan.target.path), "name": plan.target.name, "label": plan.target.kind.label, "error": plan.error,
            "hints": plan.hints, "date": cell("aufnahmedatum"), "place": cell("ort"), "description": cell("beschreibung") if (d := plan.row("beschreibung")) and d.selected else None,
            "date_now": old.show() if old else "", "place_now": gps_text(_gps(plan.target.num)),
            "file_time": show_ns(fs.fs_value) if fs else "", "file_now": show_ns(plan.target.fs.modified) if plan.target.fs else "",
            "todo": sum(1 for r in plan.rows if r.selected and r.usable and not r.fs_which),
            "todo_fs": sum(1 for r in plan.selected_fs() if r.fs_value is not None and _fs_differs(plan, r))}


def _fs_differs(plan: TransferPlan, r: Row) -> bool:
    now = getattr(plan.target.fs, r.fs_which) if plan.target.fs else None
    return now is None or abs(now - r.fs_value) > filetimes.NS // 1000  # streng: auch 1 s ist eine gewünschte Änderung


__all__ = ["Change", "edit_plan", "takeout_plan", "overview", "parse_shift", "parse_when", "parse_zone", "parse_place"]
