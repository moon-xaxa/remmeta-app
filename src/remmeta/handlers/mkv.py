"""Matroska/WebM bereinigen (PLAN.md Abschnitt 5.3, M3b2): MKV, MKA, WebM – in reinem Python.

Grund: ffmpeg wird von Smart App Control blockiert (PLAN.md Abschnitt 11 Punkt 14). Den Umbau macht
``mkvelements`` (Positivliste der Elemente, nur Bild-, Ton- und Untertitelspuren, Blöcke Byte für Byte).

Große Dateien: Das Original wird per ``mmap`` gelesen, die Kopie stückweise geschrieben (wie ``mp4``).

Prüfung danach (sauber, aber kaputt ist auch ein Fehler):
1. Je übriger Spur sind Kodierung und alle Blöcke samt Cluster-Zeitstempel Byte für Byte die des Originals
   (``mkvelements.signature``).
2. Ein zweiter Durchlauf über die Kopie findet nichts mehr und ergäbe genau dieselbe Datei.
"""

from __future__ import annotations

from pathlib import Path

from ..core import progress
from ..core.detect import FileKind
from . import mkvelements
from .base import CleanError, HandlerResult, Options
from .mp4 import PASSES, _mapped, _sentence


class MkvHandler:
    name = "Matroska/WebM"
    kinds = frozenset({"mkv", "webm"})

    def can_handle(self, kind: FileKind) -> bool:
        return kind.kind in self.kinds

    def clean(self, src: Path, dst: Path, opts: Options, *, kind: FileKind) -> HandlerResult:
        with _mapped(src) as data:
            try:
                p = mkvelements.plan(data)
                progress.expect(PASSES * p.size())
                with open(dst, "wb") as out:
                    p.write(data, out)
            except mkvelements.MkvError as e:
                raise CleanError(_sentence(str(e))) from e
            res = HandlerResult(removed=p.removed, warnings=list(p.notes))
            self._verify(data, dst)
        return res

    @staticmethod
    def _verify(original, dst: Path) -> None:
        with _mapped(dst) as cleaned:
            try:
                same = mkvelements.signature(original) == mkvelements.signature(cleaned)
                again = mkvelements.plan(cleaned)
            except mkvelements.MkvError as e:
                raise CleanError(f"Bereinigte Kopie ließ sich nicht prüfen ({e}) – abgebrochen.") from e
            if not same:
                raise CleanError("Die Bild- und Tondaten der Kopie weichen vom Original ab – abgebrochen.")
            if again.removed or not again.unchanged(cleaned):
                raise CleanError("Die Kopie ist nicht vollständig bereinigt (zweiter Durchlauf fand noch etwas: "
                                 + ("; ".join(again.removed) or "anderer Aufbau") + ") – abgebrochen.")
