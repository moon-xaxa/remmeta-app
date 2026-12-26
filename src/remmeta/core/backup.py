"""Sicherung vor dem Übertragen: unveränderte Kopie neben der Datei (PLAN-UEBERTRAGEN.md Abschnitt 19).

``foto.jpg`` → ``foto_remmeta-backup.jpg``, dann ``foto_remmeta-backup (2).jpg`` …; nie wird etwas überschrieben. Der Name ist
in jeder Sprache gleich, damit ein späterer Lauf über denselben Ordner die Sicherungen erkennt (``without_backups``).

Anders als eine bereinigte Kopie (``fsclean.py``) soll die Sicherung alles behalten: Inhalt, Zeiten, Zugriffsrechte und, soweit
das Dateisystem sie kennt, zusätzliche Datenströme und Attribute.
"""

from __future__ import annotations

import contextlib
import ctypes
import itertools
import os
import re
import secrets
import shutil
import sys
from collections.abc import Iterable
from pathlib import Path

from . import filetimes, progress
from .fsclean import _numbered, _place, same_content

MARK = "_remmeta-backup"
_NAME = re.compile(rf"(?P<stem>.+){MARK}(?: \(\d+\))?", re.S)


class BackupError(OSError):
    """Die Sicherung ließ sich nicht anlegen; der Text sagt, warum."""


def original_of(path: Path) -> Path | None:
    """Zu welcher Datei gehört diese Sicherung? ``None``: ``path`` ist dem Namen nach keine."""
    m = _NAME.fullmatch(path.stem)
    return path.with_name(m["stem"] + path.suffix) if m else None


def without_backups(files: Iterable[Path], given: Iterable[Path] = ()) -> tuple[list[Path], int]:
    """``files`` ohne Sicherungen und die Zahl der ausgelassenen. Eine ausdrücklich angegebene Sicherung (``given``) bleibt,
    außer ihr Original ist auch dabei (ganzer Ordnerinhalt markiert, ``*.jpg`` auf der Kommandozeile)."""
    files = list(files)
    key = lambda p: os.path.normcase(os.path.abspath(p))  # noqa: E731
    every, explicit = {key(f) for f in files}, {key(g) for g in given}
    keep = [f for f in files if (o := original_of(f)) is None or key(f) in explicit and key(o) not in every]
    return keep, len(files) - len(keep)


def create(src: Path) -> Path:
    """Sicherung anlegen und ihren Pfad zurückgeben. ``BackupError``, wenn das nicht vollständig gelingt (dann bleibt nichts
    liegen)."""
    want = src.with_name(f"{src.stem}{MARK}{src.suffix}")
    hidden = src.with_name(f".{secrets.token_hex(4)}.remmeta-tmp")
    try:
        times, st = filetimes.read(src), src.stat()
        if shutil.disk_usage(src.parent).free < st.st_size:
            raise BackupError("auf dem Datenträger ist nicht genug Platz")
        # bis zum Schluss nur für den Besitzer lesbar
        os.close(os.open(hidden, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        with progress.watching(hidden, st.st_size) if sys.platform != "win32" else contextlib.nullcontext():
            _copy(src, hidden)
        if hidden.stat().st_size != st.st_size:
            raise BackupError("die Kopie ist unvollständig")
        filetimes.set_times(hidden, created=times.created if filetimes.can_set_created() else None,
                            modified=times.modified, accessed=times.accessed)
        for i in itertools.count(1):
            final = _numbered(want, i)
            try:
                _place(hidden, final)
                return final
            except FileExistsError:
                continue
        raise AssertionError  # unerreichbar
    except BackupError:
        raise
    except OSError as e:
        raise BackupError(e.strerror or str(e)) from e
    finally:
        with contextlib.suppress(OSError):
            hidden.unlink(missing_ok=True)


def discard_if_unused(backup: Path, src: Path) -> bool:
    """Sicherung wieder löschen, aber nur, wenn die Datei noch genau so ist wie sie (nichts geschrieben)."""
    try:
        a, b = filetimes.read(backup), filetimes.read(src)
        same = a.modified == b.modified and (not filetimes.can_set_created() or None in (a.created, b.created)
                                             or abs(a.created - b.created) < 1000)  # macOS liefert sie auf 0,2 µs gerundet
        if not (same and same_content(backup, src)):
            return False
        backup.unlink()
        return True
    except OSError:
        return False  # im Zweifel bleibt sie liegen


def _copy(src: Path, dst: Path) -> None:
    if sys.platform == "win32":
        _copy_windows(src, dst)
        _copy_acl(src, dst)
    elif sys.platform == "darwin":
        libc = ctypes.CDLL(None, use_errno=True)
        libc.copyfile.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_uint32]
        if libc.copyfile(os.fsencode(src), os.fsencode(dst), None, 0xF) != 0:  # COPYFILE_ALL: Inhalt, Rechte, ACL, xattrs
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err))
    else:
        shutil.copyfile(src, dst)
        try:
            shutil.copystat(src, dst)
        except PermissionError:  # Dateisystem ohne Zugriffsrechte (z. B. exFAT): dort sind sie ohnehin gleich
            if (src.stat().st_mode ^ dst.stat().st_mode) & 0o777:
                raise


def _copy_windows(src: Path, dst: Path) -> None:
    """``CopyFileExW``: wie ``shutil.copy2`` mit Datenströmen und Attributen, meldet aber den Fortschritt (Windows legt die Kopie
    gleich in voller Größe an, an ihrer Größe lässt er sich nicht ablesen)."""
    from ctypes import wintypes

    large = ctypes.c_longlong
    routine = ctypes.WINFUNCTYPE(wintypes.DWORD, large, large, large, large, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
                                 wintypes.HANDLE, ctypes.c_void_p)
    seen = 0

    def report(_total, copied, *_rest) -> int:
        nonlocal seen
        progress.advance(copied - seen)
        seen = copied
        return 0  # PROGRESS_CONTINUE

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CopyFileExW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, routine, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD]
    k32.CopyFileExW.restype = wintypes.BOOL
    if not k32.CopyFileExW(os.fspath(src), os.fspath(dst), routine(report), None, None, 0x8):  # COPY_FILE_ALLOW_DECRYPTED_DESTINATION
        raise ctypes.WinError(ctypes.get_last_error())


def _copy_acl(src: Path, dst: Path) -> None:
    """Windows: eigene Zugriffsrechte der Datei übernehmen. Sonst gälten für die Sicherung nur die des Ordners, und eine private
    Datei wäre in der Sicherung für andere lesbar."""
    from ctypes import wintypes

    DACL = 0x4
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    adv.GetFileSecurityW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    adv.SetFileSecurityW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p]

    def read(path: Path) -> bytes | None:
        need = wintypes.DWORD()
        adv.GetFileSecurityW(os.fspath(path), DACL, None, 0, ctypes.byref(need))
        buf = ctypes.create_string_buffer(max(need.value, 1))
        return buf.raw if adv.GetFileSecurityW(os.fspath(path), DACL, buf, need, ctypes.byref(need)) else None

    acl = read(src)
    if acl is None or acl == read(dst):  # Dateisystem ohne Rechte oder (fast immer) schon gleich
        return
    if not adv.SetFileSecurityW(os.fspath(dst), DACL, acl):
        raise ctypes.WinError(ctypes.get_last_error())
