"""Analyzer-Interface und gemeinsamer Kontext."""

from __future__ import annotations

import lzma
import mmap
import os
import struct
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Protocol
from xml.parsers.expat import ExpatError

from ..core.detect import FileKind

if TYPE_CHECKING:
    from ..core.exiftool import ExifTool
    from .formats import Parsed
    from .model import AnalyzerResult, EmbeddedItem

# Was beim Lesen beschädigter ZIP-Dateien (und Office/EPUB/JAR/3MF darin) auftreten kann: falsche Kopfdaten,
# Entpackfehler, kaputte Namen, unbekannte Verfahren, Zeitangaben außerhalb des Kalenders
ZIP_ERRORS = (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, ValueError, NotImplementedError, RuntimeError,
              EOFError, KeyError, IndexError, zlib.error, struct.error, lzma.LZMAError)
# Dasselbe für beschädigte plists: plistlib prüft wenig und fällt je nach Schaden an verschiedenen Stellen
PLIST_ERRORS = (ValueError, ExpatError, TypeError, AttributeError, LookupError, OverflowError, RecursionError,
                struct.error)


def pil_errors() -> tuple[type[Exception], ...]:
    """Was Pillow bei unbekannten, beschädigten oder zu großen Bildern wirft (erst im Fehlerfall geladen)."""
    from PIL import Image

    return (OSError, SyntaxError, ValueError, TypeError, LookupError, EOFError, ArithmeticError, AttributeError,
            RuntimeError, MemoryError, struct.error, zlib.error, Image.DecompressionBombError)


@dataclass
class Limits:
    max_depth: int = 3  # Ebenen eingebetteter Dateien unter der obersten
    max_children: int = 200  # pro Datei
    max_child_size: int = 512 * 1024 * 1024  # größere eingebettete Dateien nicht extrahieren
    max_total_extracted: int = 2 * 1024 * 1024 * 1024  # Summe pro Aufruf (Schutz vor ZIP-Bomben)
    max_scan_bytes: int = 1024 * 1024 * 1024  # Signatursuche/Strukturanalyse nur bis hierhin
    max_strings_bytes: int = 96 * 1024 * 1024  # Textsuche: Anfang + Ende bis zu dieser Summe


@dataclass
class Options:
    limits: Limits = field(default_factory=Limits)
    engines: bool = True  # ExifTool, MediaInfo, ffprobe, Siegfried verwenden
    recurse: bool = True


class FileInput:
    """Die zu analysierende Datei. ``data`` ist ein schreibgeschützter Speicherabbild-Zugriff (mmap)."""

    def __init__(self, path: Path, kind: FileKind, *, display_name: str, depth: int, parent_name: str = "",
                 origin: str = ""):
        self.path = path
        self.origin = origin
        self.kind = kind
        self.display_name = display_name  # Originalname (eingebettete Dateien liegen im Temp-Ordner)
        self.depth = depth
        self.parent_name = parent_name
        self.size = path.stat().st_size
        self._file = None
        self._mm: mmap.mmap | bytes | None = None
        self._parsed: Parsed | None | bool = False  # False = noch nicht versucht
        # Ergebnisse der Engines für spätere Module (None = Engine lief nicht oder scheiterte)
        self.exif: dict | None = None  # ExifTool, Schlüssel „Gruppe:Tag“
        self.probe: dict | None = None  # ffprobe-JSON

    @property
    def data(self) -> mmap.mmap | bytes:
        if self._mm is None:
            if self.size == 0:
                self._mm = b""
            else:
                self._file = open(self.path, "rb")
                self._mm = mmap.mmap(self._file.fileno(), 0, access=mmap.ACCESS_READ)
        return self._mm

    @property
    def parsed(self) -> Parsed | None:
        """Struktur des Hauptformats (einmal berechnet, von mehreren Modulen genutzt)."""
        if self._parsed is False:
            from .formats import parse_main

            try:
                self._parsed = parse_main(self.kind.kind, self.data, self.size)
            except Exception:  # defekte Datei: Struktur unbekannt; die Leser des Formats melden den Schaden
                self._parsed = None
        return self._parsed  # type: ignore[return-value]

    @property
    def is_top(self) -> bool:
        return self.depth == 0

    def close(self) -> None:
        if isinstance(self._mm, mmap.mmap):
            self._mm.close()
        if self._file:
            self._file.close()
        self._mm = None
        self._file = None


@dataclass
class Context:
    options: Options
    temp_dir: Path
    exiftool: ExifTool | None = None
    extracted_total: int = 0
    _counter: int = 0

    def new_temp_path(self, name: str) -> Path:
        """Eindeutiger Pfad im Temp-Ordner; der (bereinigte) Originalname bleibt für Endungs-Hinweise erhalten."""
        self._counter += 1
        safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in os.path.basename(name))[-80:] or "datei"
        d = self.temp_dir / f"{self._counter:05d}"
        d.mkdir(parents=True, exist_ok=True)
        return d / safe


class Analyzer(Protocol):
    name: str  # für Fehlermeldungen

    def can_analyze(self, f: FileInput, ctx: Context) -> bool: ...

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult: ...


class ChildAnalyzer(Protocol):
    """Läuft nach allen Analyzern, wenn die eingebetteten Dateien schon im Temp-Ordner liegen."""

    name: str

    def analyze_children(self, f: FileInput, ctx: Context, children: list[EmbeddedItem]) -> AnalyzerResult: ...
