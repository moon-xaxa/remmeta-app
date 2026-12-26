"""Dateisystem-Ebene beim Bereinigen (PLAN.md Abschnitt 6 und Grundsätze 1, 3, 4).

- Ausgabename ``<name>_clean.<ext>`` (oder ``datei_0001.<ext>``), bei Kollision ``<name>_clean (2).<ext>``;
  nie überschreiben, nie die Quelle treffen.
- Ausgabe wird per Stream frisch geschrieben (kein ``shutil.copy``: das nähme unter Windows ADS wie
  ``Zone.Identifier`` mit), erst unter verstecktem Namen, dann exklusiv umbenannt.
- Schon vorhandene Kopien, die genau dem neuen Ergebnis entsprechen, werden erkannt (``existing_copy``).
- macOS und Linux: Die Kopie bekommt die Zugriffsrechte des Originals (eine private Datei bleibt privat).
- macOS: danach ``xattr -c``; Windows: Kontrolle, dass keine weiteren Datenströme (ADS) dranhängen.
"""

from __future__ import annotations

import contextlib
import itertools
import os
import re
import secrets
import subprocess
import sys
from collections.abc import Collection
from pathlib import Path

from . import filetimes, progress

FIXED_TIME_NS = 946_684_800 * filetimes.NS  # 2000-01-01 00:00 UTC (Option „Zeitstempel fest“)


def output_path(src: Path, *, out_dir: Path | None = None, rel_dir: Path = Path(), new_name: str | None = None) -> Path:
    """Gewünschter Zielpfad (vor der Kollisionsprüfung)."""
    base = out_dir / rel_dir if out_dir else src.parent
    return base / (new_name or f"{src.stem}_clean{src.suffix}")


def _numbered(p: Path, i: int) -> Path:
    return p if i == 1 else p.with_name(f"{p.stem} ({i}){p.suffix}")


_COPY_NAME = re.compile(r"(?P<stem>.+)_clean(?: \(\d+\))?", re.S)
_NEUTRAL_NAME = re.compile(r"(?:datei|file)_\d{4,}(?: \(\d+\))?")  # --rename, deutsch und englisch


def is_own_copy(src: Path, *, out_dir: Path | None = None, only_with_original: bool = False) -> bool:
    """Sieht ``src`` dem Namen nach wie eine Kopie von remmeta aus, die nicht noch einmal bereinigt werden muss?

    Mit Zielordner nur, wenn das Original danebenliegt oder ``src`` selbst im Zielordner liegt (sonst fehlte die Datei
    dort). ``only_with_original``: auch ohne Zielordner nur mit dem Original daneben."""
    m = _COPY_NAME.fullmatch(src.stem)
    if not m and not _NEUTRAL_NAME.fullmatch(src.stem):
        return False
    if m and src.with_name(m["stem"] + src.suffix).is_file():
        return True
    if out_dir and src.resolve().is_relative_to(out_dir.resolve()):
        return True
    return not out_dir and not only_with_original


def same_content(a: Path, b: Path) -> bool:
    try:
        if a.stat().st_size != b.stat().st_size:
            return False
        with open(a, "rb") as fa, open(b, "rb") as fb:
            while True:
                x, y = fa.read(1 << 20), fb.read(1 << 20)
                if x != y:
                    return False
                if not x:
                    return True
                progress.advance(len(x))
    except OSError:
        return False


def is_current(copy: Path, tmp: Path, *, fixed_time: bool = False) -> bool:
    """``copy`` ist genau das, was jetzt geschrieben würde: gleiche Bytes, keine zusätzlichen Datenströme und (mit
    ``fixed_time``) der feste Zeitstempel."""
    if not same_content(copy, tmp) or alternate_streams(copy):
        return False
    return not fixed_time or abs(copy.stat().st_mtime_ns - FIXED_TIME_NS) <= 2 * filetimes.NS  # FAT: 2 s genau


def existing_copy(tmp: Path, want: Path, *, source: Path, neutral: bool = False, fixed_time: bool = False,
                  ignore: Collection[Path] = ()) -> Path | None:
    """Kopie aus einem früheren Durchlauf, die ``tmp`` genau entspricht. ``ignore``: gerade erst geschriebene Kopien
    (zwei gleiche Originale sollen im selben Durchlauf zwei Kopien ergeben)."""
    if neutral:  # die Nummer hängt von der Reihenfolge ab: alle neutral benannten Dateien im Ordner vergleichen
        try:
            with os.scandir(want.parent) as it:
                found = sorted(Path(e.path) for e in it if _NEUTRAL_NAME.fullmatch(Path(e.name).stem) and e.is_file())
        except OSError:
            return None
    else:
        found = [p for i in range(1, 21) if (p := _numbered(want, i)).is_file()]
    for p in found:
        if p not in ignore and not _is_same(p, source) and is_current(p, tmp, fixed_time=fixed_time):
            return p
    return None


def _is_same(a: Path, b: Path) -> bool:
    try:
        return a.exists() and os.path.samefile(a, b)
    except OSError:
        return False


def _place(tmp: Path, final: Path) -> None:
    """Umbenennen, das nie überschreibt (wirft ``FileExistsError``)."""
    if sys.platform == "win32":
        os.rename(tmp, final)  # unter Windows schlägt rename fehl, wenn das Ziel existiert
        return
    try:
        os.link(tmp, final)  # atomar und exklusiv; tmp wird vom Aufrufer gelöscht
    except FileExistsError:
        raise
    except OSError:  # Dateisystem ohne harte Links (z. B. exFAT)
        if final.exists():
            raise FileExistsError(final) from None
        os.rename(tmp, final)


def finalize(tmp: Path, want: Path, *, source: Path, fixed_time: bool = False) -> Path:
    """Schreibt ``tmp`` als neue Datei nach ``want`` (bzw. ``want (2)`` …) und gibt den echten Pfad zurück."""
    want.parent.mkdir(parents=True, exist_ok=True)
    hidden = want.parent / f".{want.stem[:40]}.{secrets.token_hex(4)}.remmeta-tmp"
    try:
        # bis zum Schluss nur für den Besitzer lesbar
        with open(tmp, "rb") as fi, open(hidden, "xb", opener=lambda p, flags: os.open(p, flags, 0o600)) as fo:
            while chunk := fi.read(1 << 20):
                fo.write(chunk)
                progress.advance(len(chunk))
            fo.flush()
            os.fsync(fo.fileno())
        if fixed_time:
            created = FIXED_TIME_NS if filetimes.can_set_created() else None
            filetimes.set_times(hidden, created=created, modified=FIXED_TIME_NS, accessed=FIXED_TIME_NS)
        for i in itertools.count(1):
            final = _numbered(want, i)
            if _is_same(final, source):
                continue
            try:
                _place(hidden, final)
                break
            except FileExistsError:
                continue
    finally:
        hidden.unlink(missing_ok=True)
    clear_xattrs(final)
    if sys.platform != "win32":  # zuletzt: ohne Schreibrecht ginge ``xattr -c`` nicht mehr
        with contextlib.suppress(OSError):  # Dateisystem ohne Zugriffsrechte (z. B. exFAT)
            os.chmod(final, source.stat().st_mode & 0o777)
    return final


def clear_xattrs(path: Path) -> None:
    if sys.platform == "darwin" and Path("/usr/bin/xattr").is_file():
        subprocess.run(["/usr/bin/xattr", "-c", os.fspath(path)], capture_output=True, check=False)


def alternate_streams(path: Path) -> list[str]:
    """Namen zusätzlicher NTFS-Datenströme (ADS) einer Datei; außerhalb von Windows immer leer."""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    class _Data(ctypes.Structure):
        _fields_ = [("size", ctypes.c_longlong), ("name", ctypes.c_wchar * 296)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.FindFirstStreamW.restype = wintypes.HANDLE
    k32.FindFirstStreamW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(_Data), wintypes.DWORD]
    k32.FindNextStreamW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Data)]
    k32.FindClose.argtypes = [wintypes.HANDLE]
    data = _Data()
    h = k32.FindFirstStreamW(os.fspath(Path(path).absolute()), 0, ctypes.byref(data), 0)
    if h in (None, wintypes.HANDLE(-1).value):
        return []
    names: list[str] = []
    try:
        while True:
            if data.name != "::$DATA":
                names.append(data.name)
            if not k32.FindNextStreamW(h, ctypes.byref(data)):
                break
    finally:
        k32.FindClose(h)
    return names
