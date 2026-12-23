"""Schnittstelle der Bereinigen-Handler (PLAN.md Abschnitt 4)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from ..core.detect import FileKind


@dataclass(frozen=True)
class Options:
    paranoid: bool = False  # Bilder zusätzlich aus den Pixeln neu kodieren (handlers/reencode.py)


@dataclass
class HandlerResult:
    removed: list[str] = field(default_factory=list)  # menschenlesbar: "XMP (APP1)", "Text „Author“ (tEXt)"
    warnings: list[str] = field(default_factory=list)


class CleanError(RuntimeError):
    """Bereinigen gescheitert; die Meldung ist für den Nutzer gedacht."""


class Unsupported(CleanError):
    """Diese Spielart des Dateityps kann remmeta (noch) nicht bereinigen – Status „nicht unterstützt“ statt Fehler."""


class Handler(Protocol):
    name: str

    def can_handle(self, kind: FileKind) -> bool: ...

    def clean(self, src: Path, dst: Path, opts: Options, *, kind: FileKind) -> HandlerResult:
        """Liest ``src`` nur und schreibt die bereinigte Datei nach ``dst`` (existiert noch nicht)."""
        ...
