"""Fortschritt innerhalb einer großen Datei: Wer viele Bytes liest oder schreibt, meldet sie mit ``advance``.

Es läuft immer nur ein Vorgang (``ui/api.py`` sperrt); ohne ``track`` (Kommandozeile, Tests) kosten die Meldungen nichts.
Die Oberfläche fragt mit ``fraction`` nach. Ein Vorgang ohne ``expect`` (kleine Dateien, Typen ohne Zählung) hat keinen
Anteil: dann bleibt es beim Text „wird bereinigt …“ statt einer erfundenen Zahl.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator


class _Run:
    def __init__(self, area: str) -> None:
        self.area = area
        self.total = 0
        self.done = 0
        self.file: tuple[str, int] | None = None  # wachsende Datei eines anderen Programms, erwartete Größe
        self.seen = 0  # größte bisher gesehene Größe


_run: _Run | None = None


@contextlib.contextmanager
def track(area: str) -> Iterator[None]:
    """Vorgang eines Bereichs („anzeigen“, „bereinigen“, „uebertragen“)."""
    global _run
    _run = _Run(area)
    try:
        yield
    finally:
        _run = None


def expect(units: int) -> None:
    """Umfang der folgenden Arbeit, meist Bytes mal Durchgänge. Ein neuer Aufruf beginnt wieder bei 0."""
    if _run:
        _run.total, _run.done = units, 0


def advance(units: int) -> None:
    if _run:
        _run.done += units


@contextlib.contextmanager
def watching(path: str | os.PathLike[str], units: int) -> Iterator[None]:
    """Ein anderes Programm schreibt ``path``; dessen Größe zählt, bis es fertig ist (dann ``units``)."""
    run = _run
    if run:
        run.file, run.seen = (os.fspath(path), units), 0
    try:
        yield
    finally:
        if run:
            run.file = None
            run.done += units


def fraction(area: str) -> float | None:
    """Anteil zwischen 0 und 0,99 (fertig ist es erst, wenn der Vorgang endet); ``None``: nicht bekannt."""
    run = _run
    if run is None or run.area != area or run.total <= 0:
        return None
    done, file = run.done, run.file
    if file:
        with contextlib.suppress(OSError):  # noch nicht angelegt oder schon umbenannt: es gilt die letzte Größe
            run.seen = max(run.seen, min(os.stat(file[0]).st_size, file[1]))
        done += run.seen
    return min(done / run.total, 0.99)
