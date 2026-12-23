"""MediaInfo über pymediainfo (bringt libmediainfo für Windows und macOS mit)."""

from __future__ import annotations

import os
from pathlib import Path


class MediaInfoError(RuntimeError):
    pass


def library_version() -> str | None:
    try:
        from pymediainfo import MediaInfo

        return MediaInfo._get_library()[2]  # (lib, handle, Versionstext, Versionstupel)
    except (ImportError, OSError, AttributeError, IndexError, ValueError):  # fehlt oder gesperrt: „nicht gefunden“
        return None


def read(path: str | os.PathLike[str]) -> dict:
    """Alle Spuren mit allen Feldern, z. B. ``{"tracks": [{"track_type": "General", ...}, ...]}``."""
    p = Path(path)
    if not p.is_file():
        raise MediaInfoError(f"Datei nicht gefunden: {p}")
    try:
        from pymediainfo import MediaInfo

        return MediaInfo.parse(p, full=True).to_data()
    except Exception as e:  # libmediainfo fehlt, defekte Datei …
        raise MediaInfoError(f"MediaInfo konnte die Datei nicht lesen: {e}") from e
