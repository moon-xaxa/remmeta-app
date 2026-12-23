"""Dateityp-Erkennung mit Siegfried (PRONOM-Signaturen, im statischen Build enthalten)."""

from __future__ import annotations

import json
import os
from pathlib import Path

from . import tools


class SiegfriedError(RuntimeError):
    pass


def identify(path: str | os.PathLike[str], *, timeout: float = 60) -> dict:
    """Ergebnis für eine Datei, u. a. ``matches`` mit ``id`` (PUID), ``format``, ``mime``, ``basis``."""
    p = Path(path).absolute()
    if not p.is_file():
        raise SiegfriedError(f"Datei nicht gefunden: {p}")
    proc = tools.run("siegfried", ["-json", "-nr", p], timeout=timeout)
    try:
        data = json.loads(proc.stdout.decode("utf-8"))
        return data["files"][0]
    except (ValueError, KeyError, IndexError) as e:
        err = proc.stderr.decode("utf-8", "replace").strip()
        raise SiegfriedError(f"Siegfried lieferte kein Ergebnis: {err or e}") from e
