"""Aufnahmezeit: Ortszeit, Zeitzone (angegeben oder aus GPS-/UTC-Zeit abgeleitet), spätere Bearbeitung."""

from __future__ import annotations

import datetime as dt
import re

from ..base import Context, FileInput
from ..model import RISK_INFO, AnalyzerResult
from . import Tags

GROUP = "Aufnahmezeit"
_DT = re.compile(r"(\d{4}):(\d\d):(\d\d)[ T](\d\d):(\d\d):(\d\d)(?:\.\d+)?\s*(Z|[+-]\d\d:?\d\d)?")


def parse(value) -> tuple[dt.datetime, dt.timedelta | None] | None:
    """(Zeit ohne Zone, Zonen-Versatz oder None)."""
    m = _DT.search(str(value or ""))
    if not m:
        return None
    try:
        t = dt.datetime(*map(int, m.groups()[:6]))
    except ValueError:
        return None
    z = m.group(7)
    if z is None:
        return t, None
    if z == "Z":
        return t, dt.timedelta(0)
    sign = -1 if z[0] == "-" else 1
    z = z[1:].replace(":", "")
    return t, sign * dt.timedelta(hours=int(z[:2]), minutes=int(z[2:]))


def offset_text(off: dt.timedelta) -> str:
    mins = round(off.total_seconds() / 60)
    sign = "+" if mins >= 0 else "−"
    h, m = divmod(abs(mins), 60)
    return f"UTC{sign}{h}" + (f":{m:02d}" if m else "")


def derive_offset(local: dt.datetime, utc: dt.datetime) -> dt.timedelta | None:
    """Versatz Ortszeit − UTC, auf Viertelstunden gerundet; None wenn unplausibel (über 14 Stunden)."""
    diff = (local - utc).total_seconds()
    q = round(diff / 900) * 900
    if abs(q) > 14 * 3600 or abs(diff - q) > 600:
        return None
    return dt.timedelta(seconds=q)


def _fmt(t: dt.datetime) -> str:
    return t.strftime("%d.%m.%Y %H:%M:%S")


class TimeInfo:
    name = "Aufnahmezeit"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return bool(f.exif) and f.kind.family in ("image", "raw", "video", "audio")

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        t = Tags(f.exif)
        skip = ("IFD1",)
        orig = parse(t.get("DateTimeOriginal", "SubSecDateTimeOriginal", skip_groups=skip))
        zone_tag = t.get("OffsetTimeOriginal", "OffsetTime")
        zp = parse(f"2000:01:01 00:00:00{zone_tag}") if zone_tag else None
        zone = zp[1] if zp else None
        gps = parse(t.get("GPSDateTime"))
        # Videos: QuickTime-CreateDate ist laut Standard UTC; Apple speichert zusätzlich Ortszeit mit Zone
        qt_utc = parse(t.get("CreateDate", skip_groups=tuple(g for g in t.groups() if g not in ("QuickTime",))))
        apple_local = parse(t.get("CreationDate"))
        local = orig or (apple_local if apple_local else None)

        if orig:
            z = orig[1] or zone
            r.add(GROUP, "Aufnahme (Ortszeit)", _fmt(orig[0]) + (f" ({offset_text(z)})" if z else ""), risk=RISK_INFO,
                  note="Uhrzeit der Kamera/des Handys")
            if z is not None:
                r.add(GROUP, "Zeitzone (angegeben)", offset_text(z), risk=RISK_INFO,
                      note="nur ein grober Hinweis auf die Weltgegend der Aufnahme")
        if apple_local:
            r.add(GROUP, "Erstellt (Ortszeit, Apple)", _fmt(apple_local[0]) +
                  (f" ({offset_text(apple_local[1])})" if apple_local[1] is not None else ""), risk=RISK_INFO)
            if apple_local[1] is not None and not (orig and (orig[1] or zone)):
                r.add(GROUP, "Zeitzone (angegeben)", offset_text(apple_local[1]), risk=RISK_INFO,
                      note="nur ein grober Hinweis auf die Weltgegend der Aufnahme")
        if qt_utc and f.kind.family in ("video", "audio"):
            r.add(GROUP, "Erstellt (Container)", _fmt(qt_utc[0]) + " (laut Standard UTC)",
                  note="viele Kameras schreiben hier fälschlich die Ortszeit")
        # Zeitzone ableiten, wenn keine angegeben ist
        given = (orig and (orig[1] or zone)) or (apple_local and apple_local[1] is not None)
        if not given and local:
            ref = gps or (qt_utc if f.kind.family in ("video", "audio") and apple_local is None and orig else None)
            if ref:
                off = derive_offset(local[0], ref[0])
                if off is not None:
                    src = "GPS-Zeit" if ref is gps else "Container-Zeit (UTC)"
                    r.add(GROUP, "Zeitzone (abgeleitet)", offset_text(off), risk=RISK_INFO,
                          note=f"aus Ortszeit und {src}; grober Hinweis auf die Weltgegend")
        mod = parse(t.get("ModifyDate", skip_groups=skip + ("QuickTime", "Track1", "Track2", "Track3")))
        if orig and mod and mod[0] > orig[0]:
            days = (mod[0] - orig[0]).total_seconds() / 86400
            if days >= 1 / 24:
                span = f"{days:.0f} Tage" if days >= 2 else f"{days * 24:.0f} Stunden"
                r.add(GROUP, "Zuletzt geändert", f"{_fmt(mod[0])} ({span} nach der Aufnahme)", risk=RISK_INFO,
                      note="das Bild wurde nach der Aufnahme bearbeitet oder neu gespeichert")
        return r


def id3v23_date(year, tdat, time="") -> str | None:
    """Datum aus ID3v2.3 ``TYER`` (JJJJ), ``TDAT`` und ``TIME`` (HHMM) als ``JJJJ:MM:TT[ hh:mm:00]``.

    ``TDAT`` ist laut Norm TTMM; ExifTools ``Composite:DateTimeOriginal`` liest MMTT (→ „2012:28:01“). Ein offenbar
    als MMTT geschriebenes ``TDAT`` (zweiter Teil > 12, erster ≤ 12) wird trotzdem richtig gedeutet.
    """
    y, dm, hm = (str(x or "").strip() for x in (year, tdat, time))
    if not (y.isdigit() and len(y) <= 4):
        return None
    out = y.zfill(4)
    if dm.isdigit() and len(dm) <= 4:
        dm = dm.zfill(4)
        d, m = int(dm[:2]), int(dm[2:])
        if m > 12 >= d:
            d, m = m, d
        if not (1 <= m <= 12 and 1 <= d <= 31):
            return out
        out += f":{m:02d}:{d:02d}"
        if hm.isdigit() and len(hm) <= 4:
            hm = hm.zfill(4)
            out += f" {hm[:2]}:{hm[2:]}:00"
    return out
