"""Datenmodell des Viewers: Felder, Ergebnisse der Analysemodule, Bericht als Baum."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

# Bedeutung von Field.risk
RISK_NONE = ""  # neutral (Technik)
RISK_INFO = "info"  # verrät etwas, meist harmlos (Software, Gerätetyp, Zeiten)
RISK_WARN = "warn"  # verrät die Person oder den Ort (Name, GPS, Seriennummer, Pfad mit Benutzername)


@dataclass
class Field:
    name: str
    value: Any
    key: str = ""  # Rohschlüssel, z. B. "IFD0:Artist"
    note: str = ""  # kurze Erklärung für den Menschen (wird angezeigt)
    risk: str = RISK_NONE
    cat: str = ""  # interne Kategorie für Zusammenfassung/Einteilung, z. B. "Standort", "Person", "Software"
    topic: str = ""  # Bedeutungsgruppe von ExifTool (Gruppenfamilie 2: Location, Time, Author, Camera …)


@dataclass
class EmbeddedItem:
    """Eine eingebettete Datei. Entweder ``path`` (schon extrahiert) oder ``offset``+``size`` im Elternteil."""

    name: str
    origin: str  # wie gefunden, z. B. "ZIP-Eintrag", "Signatursuche", "ExifTool (ThumbnailImage)"
    size: int
    offset: int | None = None
    path: Path | None = None
    note: str = ""


@dataclass
class AnalyzerResult:
    groups: dict[str, list[Field]] = field(default_factory=dict)
    children: list[EmbeddedItem] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    preview: str = ""  # kleines Vorschaubild als data:-URL (nur Bilder)

    def add(self, group: str, name: str, value: Any, *, key: str = "", note: str = "", risk: str = "",
            cat: str = "", topic: str = "") -> Field:
        f = Field(name, value, key, note, risk, cat, topic)
        self.groups.setdefault(group, []).append(f)
        return f

    def unread(self, group: str, parts: Iterable[str], *, too_big: bool = False) -> None:
        """Hinweis auf Teile, die im Bericht fehlen: ein Eintrag für alle, ohne Teile keiner."""
        names = list(dict.fromkeys(parts))
        if names:
            text = ", ".join(names[:5]) + (f" … (+{len(names) - 5})" if len(names) > 5 else "")
            self.add(group, "Hinweis", f"zu groß, daher nicht untersucht: {text}" if too_big else
                     f"nicht lesbar, daher nicht untersucht: {text}")


@dataclass
class Report:
    name: str  # Anzeigename (bei eingebetteten Dateien relativ zum Elternteil)
    size: int
    kind: str
    family: str
    label: str
    mime: str
    path: str | None = None  # nur bei der obersten Datei
    origin: str = ""  # bei eingebetteten Dateien: wie gefunden
    offset: int | None = None
    depth: int = 0
    groups: dict[str, list[Field]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)  # Analysemodule, die gescheitert sind
    children: list[Report] = field(default_factory=list)
    skipped_children: list[str] = field(default_factory=list)  # wegen Limits nicht analysiert
    preview: str = ""  # kleines Vorschaubild als data:-URL (nur Bilder; nicht im JSON-Export)

    def to_dict(self) -> dict:
        return asdict(self)

    def all_warnings(self) -> list[str]:
        """Warnungen dieser Datei und aller eingebetteten (mit Herkunft)."""
        out = list(self.warnings)
        for c in self.children:
            out += [f"{c.name}: {w}" for w in c.all_warnings()]
        return out

    def field(self, group: str, name: str) -> Field | None:
        return next((f for f in self.groups.get(group, []) if f.name == name), None)

    def walk(self):
        yield self
        for c in self.children:
            yield from c.walk()
