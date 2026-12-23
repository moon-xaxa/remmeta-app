"""Einstellungen des Nutzers (Sprache, Darstellung, Sicherung vor dem Übertragen) in einer kleinen JSON-Datei im Einstellungsordner des Systems.

Die Datei enthält nur diese drei Werte, nie Dateinamen, Pfade oder den Verlauf. ``REMMETA_CONFIG_DIR`` legt einen
anderen Ordner fest (Tests, Mac-Build in ``~/remmeta``); ``REMMETA_LANG`` geht der gespeicherten Sprache vor.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

DEFAULTS = {"language": "system", "theme": "system", "backup": "on"}
CHOICES = {"language": ("system", "de", "en"), "theme": ("system", "light", "dark"), "backup": ("on", "off")}


def path() -> Path:
    override = os.environ.get("REMMETA_CONFIG_DIR")
    if override:
        return Path(override) / "settings.json"
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "remmeta" / "settings.json"


def _valid(raw: object) -> dict[str, str]:
    raw = raw if isinstance(raw, dict) else {}
    return {k: raw[k] if raw.get(k) in CHOICES[k] else v for k, v in DEFAULTS.items()}


def load() -> dict[str, str]:
    """Gespeicherte Einstellungen; fehlende, unlesbare oder ungültige Werte = Standard."""
    try:
        return _valid(json.loads(path().read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return dict(DEFAULTS)


def save(changes: dict[str, str]) -> dict[str, str]:
    """Änderungen übernehmen und schreiben. ``OSError``, wenn das nicht geht."""
    new = _valid(load() | {k: v for k, v in changes.items() if v in CHOICES.get(k, ())})
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(new, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)
    return new


def apply_language() -> str:
    """Sprache aus ``REMMETA_LANG`` oder den Einstellungen setzen (beim Start von App und Kommandozeile)."""
    from .. import i18n

    return i18n.set_language(os.environ.get("REMMETA_LANG") or load()["language"])
