"""Findet die externen Programme (ExifTool, ffmpeg, ffprobe, Siegfried).

Suchreihenfolge:
1. im PyInstaller-Bundle (``sys._MEIPASS/vendor/<plattform>/``),
2. in ``vendor/<plattform>/`` neben ``src/``: im Projektordner (geladen von ``scripts/fetch_tools.py``) und im
   gebauten Windows-Programm (``scripts/bauen/windows.py``),
3. im PATH – nur bei der Entwicklung, nie in der gebauten App.
"""

from __future__ import annotations

import functools
import os
import platform
import shutil
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]

# Pfad relativ zu vendor/<plattform>/ und Name im PATH
_LAYOUT: dict[str, tuple[str, str]] = {
    "exiftool": ("exiftool/exiftool", "exiftool"),
    "ffmpeg": ("ffmpeg/bin/ffmpeg", "ffmpeg"),
    "ffprobe": ("ffmpeg/bin/ffprobe", "ffprobe"),
    "siegfried": ("siegfried/sf", "sf"),
}

TOOL_NAMES: tuple[str, ...] = tuple(_LAYOUT)


class ToolNotFoundError(RuntimeError):
    pass


@dataclass(frozen=True)
class ToolCommand:
    name: str
    argv: tuple[str, ...]  # Programm (+ ggf. Interpreter), ohne Argumente
    source: str  # "bundle", "vendor" oder "PATH"

    @property
    def path(self) -> Path:
        return Path(self.argv[-1])


def platform_tag() -> str:
    machine = platform.machine().lower()
    arch = "arm64" if machine in ("arm64", "aarch64") else "x64"
    if sys.platform == "win32":
        return f"windows-{arch}"
    if sys.platform == "darwin":
        return f"macos-{arch}"
    return f"linux-{arch}"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False)) and hasattr(sys, "_MEIPASS")


def is_built() -> bool:
    """Weitergegebenes Programm (nicht der Projektordner). Windows: ``scripts/bauen/windows.py`` legt die Datei an."""
    return is_frozen() or (PROJECT_ROOT / "remmeta-build.json").is_file()


def _vendor_dirs() -> list[tuple[str, Path]]:
    tag = platform_tag()
    dirs: list[tuple[str, Path]] = []
    if is_frozen():
        dirs.append(("bundle", Path(sys._MEIPASS) / "vendor" / tag))  # type: ignore[attr-defined]
    dirs.append(("vendor", PROJECT_ROOT / "vendor" / tag))
    return dirs


def _argv_for(name: str, exe: Path) -> tuple[str, ...]:
    # ExifTool ist auf macOS ein Perl-Skript; immer mit dem System-Perl starten.
    if name == "exiftool" and sys.platform != "win32" and Path("/usr/bin/perl").is_file():
        # Linux: Archive::Zip (für Office-Dateien) fehlt dem Perl des Systems meist und liegt deshalb bei
        extra = exe.parents[1] / "perl-archive-zip" / "lib"
        return ("/usr/bin/perl", *(("-I", str(extra)) if extra.is_dir() else ()), str(exe))
    # Windows: exiftool.exe ist nur ein Startprogramm für das mitgelieferte Perl (exiftool_files/). Smart App Control
    # blockiert es seit 16.12.2026, das Perl selbst nicht → Perl direkt mit exiftool.pl starten (dasselbe ExifTool).
    if name == "exiftool" and sys.platform == "win32":
        files = exe.parent / "exiftool_files"
        if (files / "perl.exe").is_file() and (files / "exiftool.pl").is_file():
            return (str(files / "perl.exe"), str(files / "exiftool.pl"))
    return (str(exe),)


@functools.cache
def find(name: str) -> ToolCommand:
    if name not in _LAYOUT:
        raise KeyError(f"Unbekanntes Programm: {name}")
    rel, path_name = _LAYOUT[name]
    if sys.platform == "win32":
        rel += ".exe"
    for source, base in _vendor_dirs():
        exe = base / rel
        if exe.is_file():
            return ToolCommand(name, _argv_for(name, exe), source)
    if not is_built():
        found = shutil.which(path_name)
        if found:
            return ToolCommand(name, _argv_for(name, Path(found)), "PATH")
    raise ToolNotFoundError(
        f"{name} wurde nicht gefunden. Bitte zuerst `python scripts/fetch_tools.py` ausführen."
    )


def popen_kwargs() -> dict:
    """Gemeinsame Optionen für Unterprozesse: keine Shell, unter Windows kein Konsolenfenster."""
    kwargs: dict = {"shell": False}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    return kwargs


def run(name: str, args: Sequence[str | os.PathLike[str]], *, timeout: float = 120) -> subprocess.CompletedProcess[bytes]:
    """Startet ein Programm mit Argumentliste und gibt stdout/stderr als Bytes zurück."""
    cmd = [*find(name).argv, *map(os.fspath, args)]
    return subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=timeout,
        check=False,
        **popen_kwargs(),
    )


def _first_line(data: bytes) -> str:
    text = data.decode("utf-8", "replace").strip()
    return text.splitlines()[0] if text else ""


def versions() -> dict[str, str | None]:
    """Versionen aller Programme; None, wenn eins fehlt oder nicht startet."""
    probes = {
        "exiftool": ["-ver"],
        "ffmpeg": ["-hide_banner", "-version"],
        "ffprobe": ["-hide_banner", "-version"],
        "siegfried": ["-version"],
    }
    result: dict[str, str | None] = {}
    for name, args in probes.items():
        try:
            proc = run(name, args, timeout=30)
            line = _first_line(proc.stdout).split(" Copyright")[0]
            result[name] = line if proc.returncode == 0 and line else None
        except (ToolNotFoundError, OSError, subprocess.TimeoutExpired):
            result[name] = None
    from . import mediainfo

    result["mediainfo"] = mediainfo.library_version()
    return result
