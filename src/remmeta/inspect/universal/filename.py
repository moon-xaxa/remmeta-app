"""Hinweise aus dem Dateinamen: Herkunft (App, Kamera, Plattform) und Datum."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from pathlib import PurePath

from ..base import Context, FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult

GROUP = "Dateiname"


@dataclass
class NameHint:
    source: str  # Herkunft
    date: str | None = None
    detail: str = ""
    link: str | None = None  # nur anzeigen, nie selbst aufrufen
    risk: str = RISK_INFO


def _date(y, mo, d, h=None, mi=None, s=None) -> str | None:
    try:
        parts = [int(y), int(mo), int(d)] + [int(x) for x in (h, mi, s) if x is not None]
        when = dt.datetime(*parts)
    except (ValueError, TypeError):
        return None
    if not (1990 <= when.year <= dt.date.today().year + 1):
        return None
    return when.strftime("%Y-%m-%d %H:%M:%S" if h is not None else "%Y-%m-%d")


def _utc(d: str | None) -> str | None:
    return f"{d} UTC" if d else None


def _unix(ts: str) -> str | None:
    try:
        v = int(ts)
        if len(ts) == 13:
            v //= 1000
        when = dt.datetime.fromtimestamp(v, dt.UTC)
    except (ValueError, OverflowError, OSError):
        return None
    if not (2005 <= when.year <= dt.date.today().year + 1):
        return None
    return when.strftime("%Y-%m-%d %H:%M:%S UTC")


D = r"(\d{4})-?(\d{2})-?(\d{2})"
T = r"(\d{2})[-.:]?(\d{2})[-.:]?(\d{2})"

# (Muster, Funktion -> NameHint)
_RULES: list[tuple[re.Pattern[str], object]] = [
    (re.compile(rf"^PXL_{D}_{T}", re.I), lambda m: NameHint("Google-Pixel-Kamera", _utc(_date(*m.groups())))),
    (re.compile(rf"^(?:IMG|VID)_{D}_{T}", re.I), lambda m: NameHint("Android-Kamera", _date(*m.groups()))),
    (re.compile(rf"^(?:IMG|VID)-{D}-WA\d+", re.I), lambda m: NameHint("WhatsApp (Android)", _date(*m.groups()))),
    (re.compile(rf"^WhatsApp (?:Image|Video|Audio|Ptt) {D} at {T}", re.I),
     lambda m: NameHint("WhatsApp (iPhone/Desktop)", _date(*m.groups()))),
    (re.compile(rf"^WhatsApp (?:Bild|Video|Audio|Ptt) {D} um {T}", re.I),
     lambda m: NameHint("WhatsApp (Desktop, deutsch)", _date(*m.groups()))),
    (re.compile(rf"^PTT-{D}-WA\d+", re.I), lambda m: NameHint("WhatsApp-Sprachnachricht", _date(*m.groups()))),
    (re.compile(rf"^signal-{D}-{T}", re.I), lambda m: NameHint("Signal", _date(*m.groups()))),
    (re.compile(rf"^photo_{D}_{T}", re.I), lambda m: NameHint("Telegram (Desktop)", _date(*m.groups()))),
    (re.compile(rf"^(?:video|file)_{D}_{T}", re.I), lambda m: NameHint("Telegram (Desktop)", _date(*m.groups()))),
    (re.compile(rf"^Screenshot_{D}[-_]{T}(?:_(.+))?", re.I),
     lambda m: NameHint("Android-Bildschirmfoto", _date(*m.groups()[:6]),
                        f"App: {m.group(7)}" if m.group(7) else "")),
    (re.compile(rf"^Screenshot {D} at {T}", re.I), lambda m: NameHint("macOS-Bildschirmfoto", _date(*m.groups()))),
    (re.compile(rf"^Bildschirmfoto {D} um {T}", re.I), lambda m: NameHint("macOS-Bildschirmfoto (deutsch)",
                                                                           _date(*m.groups()))),
    (re.compile(rf"^Screenshot {D} {T}", re.I), lambda m: NameHint("Windows-Bildschirmfoto (Snipping Tool)",
                                                                    _date(*m.groups()))),
    (re.compile(rf"^Bildschirmfoto vom {D} {T}", re.I), lambda m: NameHint("Linux-Bildschirmfoto (GNOME)",
                                                                            _date(*m.groups()))),
    (re.compile(r"^Screenshot \((\d+)\)$", re.I), lambda m: NameHint("Windows-Bildschirmfoto (Win+Druck)")),
    (re.compile(r"^FB_IMG_(\d{13})", re.I), lambda m: NameHint("Facebook", _unix(m.group(1)))),
    (re.compile(r"^received_(\d{10,20})", re.I), lambda m: NameHint("Facebook Messenger", detail=f"ID {m.group(1)}")),
    (re.compile(r"^Snapchat-(\d+)", re.I), lambda m: NameHint("Snapchat")),
    (re.compile(r"^(?:image|unknown)(?:\d+)?$", re.I), lambda m: NameHint("Möglicherweise Discord/Zwischenablage",
                                                                       detail="Standardname beim Einfügen")),
    (re.compile(r"^(?:MVIMG|PANO|BURST\d*)_" + D, re.I), lambda m: NameHint("Google-Kamera (Bewegung/Panorama/Serie)",
                                                                            _date(*m.groups()))),
    (re.compile(r"^IMG_E?\d{4}$", re.I), lambda m: NameHint("iPhone/iPad oder Canon-Kamera",
                                                         detail="E = in der Fotos-App bearbeitet"
                                                         if m.group().upper().startswith("IMG_E") else "")),
    (re.compile(r"^DSCN?\d{4}$", re.I), lambda m: NameHint("Nikon-Kamera (DSCN: Coolpix)")),
    (re.compile(r"^DSC_\d{4}$", re.I), lambda m: NameHint("Nikon- oder Sony-Kamera")),
    (re.compile(r"^DSC\d{5}$", re.I), lambda m: NameHint("Sony-Kamera")),
    (re.compile(r"^_?DSC\d{4}$", re.I), lambda m: NameHint("Sony- oder Nikon-Kamera")),
    (re.compile(r"^P\d{7}$", re.I), lambda m: NameHint("Panasonic/Olympus-Kamera")),
    (re.compile(r"^DSCF\d{4}$", re.I), lambda m: NameHint("Fujifilm-Kamera")),
    (re.compile(r"^(?:GOPR|GH\d{2}|GX\d{2}|GP\d{2})\d{4}$", re.I), lambda m: NameHint("GoPro-Kamera")),
    (re.compile(r"^DJI_(\d{14}|\d{4})", re.I),
     lambda m: NameHint("DJI-Drohne/Kamera", _date(m.group(1)[:4], m.group(1)[4:6], m.group(1)[6:8], m.group(1)[8:10],
                                                   m.group(1)[10:12], m.group(1)[12:14])
                        if len(m.group(1)) == 14 else None)),
    (re.compile(r"^(?:Rec|Recording|Aufnahme|Neue Aufnahme|New Recording)[ _-]?(\d+)?", re.I),
     lambda m: NameHint("Sprachaufnahme-App")),
    (re.compile(r"^[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}$", re.I),
     lambda m: NameHint("UUID-Name (z. B. iOS-Export, AirDrop, Messenger)")),
    (re.compile(r"^[0-9a-f]{32}$"),
     lambda m: NameHint("Möglicherweise Pinterest-Bild-ID (oder ein anderer MD5-Hash)",
                        detail="Pinterest benennt Bilder nach einem 32-stelligen Hex-Wert",
                        link=f"https://i.pinimg.com/originals/{m.group()[:2]}/{m.group()[2:4]}/{m.group()[4:6]}/"
                             f"{m.group()}.jpg")),
    (re.compile(r"^(\d{10}|\d{13})$"), lambda m: NameHint("Zeitstempel als Name", _unix(m.group(1)))),
]
_COPY = re.compile(r"(?: \(\d+\)| - Kopie(?: \(\d+\))?| - Copy(?: \(\d+\))?| copy(?: \d+)?|_copy)$", re.I)


def interpret(filename: str) -> list[NameHint]:
    stem = PurePath(filename).stem
    hints: list[NameHint] = []
    copy = _COPY.search(stem)
    if copy:
        hints.append(NameHint("Kopie", detail=f"Namenszusatz „{copy.group().strip()}“"))
        stem = stem[:copy.start()]
    for pat, fn in _RULES:
        m = pat.search(stem)
        if m:
            hint = fn(m)  # type: ignore[operator]
            if hint is not None:
                hints.append(hint)
                break
    return hints


class Filename:
    name = "Dateiname"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        from ..special.archive import REAL_NAME_ORIGINS

        return f.is_top or f.origin.startswith(REAL_NAME_ORIGINS)  # nur echte Namen, keine erzeugten

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        hints = interpret(f.display_name)
        if not hints:
            r.add(GROUP, "Deutung", "kein bekanntes Namensmuster")
        for h in hints:
            r.add(GROUP, "Herkunft", h.source + (f" ({h.detail})" if h.detail else ""), risk=h.risk)
            if h.date:
                r.add(GROUP, "Datum im Namen", h.date, risk=RISK_WARN)
            if h.link:
                r.add(GROUP, "Möglicher Link (nur zum selbst Öffnen)", h.link)
        if any(h.date for h in hints):
            r.warnings.append("Dateiname enthält ein Datum")
        return r
