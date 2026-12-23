"""Bericht fürs Bereinigen (PLAN.md Abschnitt 7): Status, vorher / entfernt / übrig, Hinweise; JSON und Text."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..i18n import tr, tr_clean

CLEAN = "sauber"
HINTS = "hinweise"
UNSUPPORTED = "nicht_unterstuetzt"
ERROR = "fehler"
SKIPPED = "uebersprungen"  # schon bereinigt und seitdem unverändert: nichts geschrieben

STATUS_LABEL = {CLEAN: "Sauber", HINTS: "Sauber mit Hinweisen", UNSUPPORTED: "Nicht unterstützt", ERROR: "Fehler",
                SKIPPED: "Schon bereinigt"}
STATUS_MARK = {CLEAN: "✓", HINTS: "◐", UNSUPPORTED: "–", ERROR: "✗", SKIPPED: "="}

def metadata_entries(meta: dict) -> dict[str, str]:
    """ExifTool-Ausgabe (``-G1``) ohne rein technische Angaben: ``{"IFD0:Artist": "…"}``."""
    from .residual import is_technical

    out: dict[str, str] = {}
    for key, value in meta.items():
        if ":" not in key or is_technical(key):
            continue
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        out[key] = text if len(text) <= 300 else text[:300] + " …"
    return out


@dataclass
class CleanReport:
    source: str
    kind: str = ""
    kind_label: str = ""
    status: str = ERROR
    output: str | None = None  # Kopie; bei SKIPPED die schon vorhandene (None: ``source`` ist selbst eine Kopie)
    removed: list[str] = field(default_factory=list)  # Teile der Datei (Segmente, Chunks, angehängte Daten)
    before: dict[str, str] = field(default_factory=dict)  # Metadaten-Einträge vorher
    after: dict[str, str] = field(default_factory=dict)  # … in der bereinigten Kopie
    residual: list[str] = field(default_factory=list)  # Einträge der Kopie, die die Nachkontrolle nicht kennt
    warnings: list[str] = field(default_factory=list)
    error: str | None = None

    @property
    def removed_entries(self) -> list[str]:
        return [k for k in self.before if k not in self.after]

    @property
    def ok(self) -> bool:
        return self.status in (CLEAN, HINTS)

    def to_dict(self) -> dict:
        return asdict(self) | {"status_text": STATUS_LABEL[self.status], "removed_entries": self.removed_entries}

    def summary_line(self) -> str:
        name = Path(self.source).name
        mark = STATUS_MARK[self.status]
        if self.ok:
            n = len(self.removed_entries)
            what = f"{n} Einträge entfernt" if n != 1 else "1 Eintrag entfernt"
            if self.removed:
                what += f", {len(self.removed)} Teil" + ("e" if len(self.removed) != 1 else "") + " der Datei"
            return f"{mark} {name} → {Path(self.output or '').name}  ({tr(STATUS_LABEL[self.status])}, {tr(what)})"
        if self.status == SKIPPED:
            return (f"{mark} {name}  " + tr("Schon bereinigt und unverändert, übersprungen")
                    + (f" ({Path(self.output).name})" if self.output else ""))
        return f"{mark} {name}  {tr(STATUS_LABEL[self.status])}: {tr(self.error)}"

    def detail_lines(self) -> list[str]:
        lines: list[str] = []
        if self.removed:
            lines.append("  " + tr("Entfernte Teile:"))
            lines += [f"    - {tr(x)}" for x in self.removed]
        if self.removed_entries:
            lines.append("  " + tr("Entfernte Einträge:"))
            lines += [f"    - {k} = {self.before[k][:80]}" for k in self.removed_entries]
        if self.after:
            lines.append("  " + tr("Übrig:"))
            lines += [f"    - {k} = {v[:80]}" for k, v in self.after.items()]
        return lines


def totals(reports: list[CleanReport]) -> str:
    """„3 von 4 Dateien bereinigt …“, Übersprungene getrennt gezählt."""
    ok, skipped = sum(r.ok for r in reports), sum(r.status == SKIPPED for r in reports)
    if skipped and skipped == len(reports):
        return tr("Nichts zu tun: alles ist schon bereinigt und unverändert.")
    line = tr(f"{ok} von {len(reports) - skipped} Dateien bereinigt. Die Originale sind unverändert.")
    return line + (" " + tr(f"{skipped} übersprungen (schon bereinigt und unverändert).") if skipped else "")


def to_json(reports: list[CleanReport]) -> str:
    return json.dumps([tr_clean(r.to_dict()) for r in reports], ensure_ascii=False, indent=2)


def to_text(reports: list[CleanReport]) -> str:
    import datetime as dt

    lines = [tr(f"remmeta – Bereinigen ({dt.datetime.now().astimezone():%d.%m.%Y %H:%M})"), ""]
    for r in reports:
        lines.append(r.summary_line())
        if r.output:
            lines.append(f"  {tr('Kopie:')} {r.output}")
        lines += [f"  {tr('Hinweis:')} {tr(w)}" for w in r.warnings]
        lines += r.detail_lines()
        lines.append("")
    lines.append(totals(reports))
    lines.append(tr("Entfernt Metadaten, nicht den Inhalt (Text, Gesichter, Stimmen)."))
    return "\n".join(lines) + "\n"
