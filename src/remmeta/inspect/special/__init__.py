"""Schicht 3: Spezial-Analysen nach Dateityp (PLAN-ANZEIGE.md Abschnitt 3).

Sie laufen nach den Engines und nutzen deren Ergebnisse (``FileInput.exif``/``probe``) sowie die Struktur
(``FileInput.parsed``). Jede Analyse zeigt nur, was die Engines nicht oder nur roh zeigen, mit Erklärung.
"""

from __future__ import annotations

from typing import Any


class Tags:
    """ExifTool-Ergebnis nach Tag-Namen (ohne Gruppe). Doppelte („Tag (2)“) und leere Werte werden übergangen."""

    def __init__(self, exif: dict | None):
        self.items: list[tuple[str, str, Any]] = []
        for key, value in (exif or {}).items():
            group, _, tag = key.partition(":")
            if not tag or group in ("System", "File", "ExifTool"):
                continue
            tag = tag.split(" (")[0]
            self.items.append((group, tag, value))
        self.by_tag: dict[str, list[tuple[str, Any]]] = {}
        for group, tag, value in self.items:
            self.by_tag.setdefault(tag, []).append((group, value))

    def get(self, *names: str, skip_groups: tuple[str, ...] = ()) -> Any:
        for n in names:
            for group, value in self.by_tag.get(n, []):
                if group in skip_groups or empty(value):
                    continue
                return value
        return None

    def with_group(self, *names: str) -> tuple[str, Any] | None:
        for n in names:
            for group, value in self.by_tag.get(n, []):
                if not empty(value):
                    return group, value
        return None

    def __contains__(self, name: str) -> bool:
        return self.get(name) is not None

    def groups(self) -> set[str]:
        return {g for g, _, _ in self.items}


def empty(value: Any) -> bool:
    if value is None:
        return True
    s = str(value).strip()
    return s in ("", "0000:00:00 00:00:00", "Unknown", "unknown") or s.startswith("0000:00:00")


def as_float(value: Any) -> float | None:
    try:
        return float(str(value).split()[0])
    except (ValueError, IndexError):
        return None
