"""Schreibweise für Zahlen, Größen, Dauern und Zeitpunkte (eine Stelle für alle Ausgaben).

Zahlen richten sich nach der gewählten Sprache; Zeitpunkte entstehen deutsch und werden mit den übrigen Texten
übersetzt (``i18n``).
"""

from __future__ import annotations

import re

from .. import i18n


def num(x: float | int, digits: int = 0, *, strip: bool = False) -> str:
    """1234567.891 → "1.234.567,89" (englisch: "1,234,567.89"). ``strip``: Nullen am Ende weglassen."""
    s = f"{x:,.{digits}f}"
    if strip and "." in s:
        s = s.rstrip("0").rstrip(".")
    if i18n.language() == "en":
        return s
    return s.replace(",", "\x00").replace(".", ",").replace("\x00", ".")


def size(n: int, *, exact: bool = True) -> str:
    """1354436 → "1,3 MB (1.354.436 B)"; ``exact=False`` → "1,3 MB"."""
    value = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return f"{num(n)} B"
            short = f"{num(value, 1)} {unit}"
            return f"{short} ({num(n)} B)" if exact else short
        value /= 1024
    return f"{num(n)} B"


def duration(seconds: float) -> str:
    """0.1 → "0,1 s", 75 → "1:15 min", 3725 → "1:02:05 h"."""
    if seconds < 60:
        return f"{num(seconds, 1 if seconds < 10 else 0, strip=seconds >= 10)} s"
    total = int(round(seconds))
    h, rest = divmod(total, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d} h" if h else f"{m}:{s:02d} min"


_EXIF_DATE = re.compile(r"^(\d{4})[:\-](\d{2})[:\-](\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?(\.\d+)?)?\s*(.*)$")


def date(value: str) -> str:
    """ExifTool-/ISO-Zeitpunkt → "06.05.2024 07:08:09" (Zeitzone bleibt als Anhang stehen)."""
    m = _EXIF_DATE.match(str(value).strip())
    if not m:
        return str(value)
    y, mo, d, hh, mm, ss, _frac, rest = m.groups()
    out = f"{d}.{mo}.{y}"
    if hh:
        out += f" {hh}:{mm}" + (f":{ss}" if ss else "")
    rest = rest.strip()
    if rest in ("Z", "+00:00"):
        out += " UTC"
    elif rest:
        out += f" ({rest})" if not rest.startswith(("+", "-")) else f" {rest}"
    return out


def parse_number(value) -> float | None:
    """Zahl aus einem Engine-Wert ("72", "1.00 s", "3780") oder None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    m = re.match(r"^\s*(-?\d+(?:\.\d+)?)", str(value))
    return float(m.group(1)) if m else None
