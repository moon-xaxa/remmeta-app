"""MP4-Container bereinigen (PLAN.md Abschnitt 5.3, M3a2/M3b1): MP4, M4V, MOV und M4A – in reinem Python.

Grund: ffmpeg wird von Smart App Control blockiert (PLAN.md Abschnitt 11 Punkt 14). Den Umbau macht ``mp4boxes``
(Positivliste der Kästen, nur Ton-, Video- und Untertitelspuren, ``mdat`` neu aus deren Chunks).

Große Dateien (Videos, Hörbücher): Das Original wird per ``mmap`` gelesen statt ganz in den Speicher, die Kopie
stückweise geschrieben. Im Speicher liegen nur ``moov`` (Spurbeschreibung) und jeweils ein Datenblock.

Prüfung danach (sauber, aber kaputt ist auch ein Fehler):
1. Je übriger Spur sind Kodierung (``stsd``), Zeit- und Sample-Tabellen, Edit-Liste und alle Daten-Chunks
   Byte für Byte die des Originals (``mp4boxes.signature``).
2. Ein zweiter Durchlauf über die Kopie findet nichts mehr und ergäbe genau dieselbe Datei.
"""

from __future__ import annotations

import mmap
from contextlib import contextmanager
from pathlib import Path

from ..core import progress
from ..core.detect import FileKind
from . import mp4boxes
from .base import CleanError, HandlerResult, Options

# Etwa gleich lange Durchgänge: schreiben, Original und Kopie prüfen, Kopie ans Ziel legen (``fsclean``)
PASSES = 4


@contextmanager
def _mapped(path: Path):
    with open(path, "rb") as fh:
        if fh.seek(0, 2) == 0:
            yield b""
            return
        mm = mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            yield mm
        finally:
            mm.close()


class Mp4Handler:
    name = "MP4/MOV"
    kinds = frozenset({"mp4", "mov", "m4a"})

    def can_handle(self, kind: FileKind) -> bool:
        return kind.kind in self.kinds

    def clean(self, src: Path, dst: Path, opts: Options, *, kind: FileKind) -> HandlerResult:
        with _mapped(src) as data:
            try:
                p = mp4boxes.plan(data)
                progress.expect(PASSES * p.size())
                with open(dst, "wb") as out:
                    p.write(data, out)
            except mp4boxes.Mp4Error as e:
                raise CleanError(_sentence(str(e))) from e
            res = HandlerResult(removed=p.removed, warnings=list(p.notes))
            self._verify(data, dst, kind)
        return res

    @staticmethod
    def _verify(original, dst: Path, kind: FileKind) -> None:
        what = "Tondaten" if kind.kind == "m4a" else "Bild- und Tondaten"
        with _mapped(dst) as cleaned:
            try:
                same = mp4boxes.signature(original) == mp4boxes.signature(cleaned)
                again = mp4boxes.plan(cleaned)
            except mp4boxes.Mp4Error as e:
                raise CleanError(f"Bereinigte Kopie ließ sich nicht prüfen ({e}) – abgebrochen.") from e
            if not same:
                raise CleanError(f"Die {what} der Kopie weichen vom Original ab – abgebrochen.")
            if again.removed or not again.unchanged(cleaned):
                raise CleanError("Die Kopie ist nicht vollständig bereinigt (zweiter Durchlauf fand noch etwas: "
                                 + ("; ".join(again.removed) or "anderer Aufbau") + ") – abgebrochen.")


def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:]
