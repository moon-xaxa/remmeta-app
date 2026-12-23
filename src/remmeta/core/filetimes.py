"""Dateisystem-Zeiten lesen und setzen (Erstellt, Geändert, Zugriff) – Windows und macOS.

Zeiten sind ganze Nanosekunden seit 1970 (UTC), wie ``os.stat().st_mtime_ns``. Gebraucht vom Bereich
„Übertragen“ (PLAN-UEBERTRAGEN.md Abschnitt 6.4), später auch von ``fsclean.py`` (PLAN.md Abschnitt 6).
"""

from __future__ import annotations

import ctypes
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

NS = 1_000_000_000


@dataclass(frozen=True)
class FileTimes:
    created: int | None  # None: vom System/Dateisystem nicht geliefert
    modified: int
    accessed: int


def read(path: str | os.PathLike[str]) -> FileTimes:
    st = os.stat(path)
    created = getattr(st, "st_birthtime_ns", None)
    if created is None and hasattr(st, "st_birthtime"):
        created = int(st.st_birthtime * NS)
    if created is None and sys.platform == "win32":  # Python < 3.12: st_ctime ist unter Windows das Erstelldatum
        created = st.st_ctime_ns
    return FileTimes(created, st.st_mtime_ns, st.st_atime_ns)


def can_set_created() -> bool:
    return sys.platform in ("win32", "darwin")


class FileTimeError(OSError):
    pass


def set_times(
    path: str | os.PathLike[str],
    *,
    created: int | None = None,
    modified: int | None = None,
    accessed: int | None = None,
) -> None:
    """Setzt die angegebenen Zeiten; ``None`` lässt die jeweilige Zeit unverändert."""
    p = os.fspath(Path(path).absolute())
    if sys.platform == "win32":
        _set_windows(p, created, modified, accessed)
        return
    if modified is not None or accessed is not None:
        cur = read(p)
        os.utime(p, ns=(accessed if accessed is not None else cur.accessed,
                        modified if modified is not None else cur.modified))
    if created is not None:
        if sys.platform != "darwin":
            raise FileTimeError("Erstelldatum lässt sich auf diesem System nicht setzen")
        # Erst nach utime: liegt das Änderungsdatum vor dem Erstelldatum, zieht macOS das Erstelldatum nach.
        _set_macos_created(p, created)


# --- Windows ------------------------------------------------------------------------------------

_EPOCH_AS_FILETIME = 116444736000000000  # 1601-01-01 → 1970-01-01 in 100-ns-Schritten


def _set_windows(path: str, created: int | None, modified: int | None, accessed: int | None) -> None:
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k32.SetFileTime.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]

    FILE_WRITE_ATTRIBUTES = 0x100
    SHARE_ALL = 0x1 | 0x2 | 0x4
    OPEN_EXISTING = 3
    FILE_FLAG_BACKUP_SEMANTICS = 0x02000000  # erlaubt auch Ordner
    handle = k32.CreateFileW(path, FILE_WRITE_ATTRIBUTES, SHARE_ALL, None, OPEN_EXISTING,
                             FILE_FLAG_BACKUP_SEMANTICS, None)
    if handle in (None, wintypes.HANDLE(-1).value):
        err = ctypes.get_last_error()
        raise FileTimeError(err, f"Datei lässt sich nicht öffnen (Windows-Fehler {err})", path)

    def ft(ns: int | None):
        if ns is None:
            return None
        v = ctypes.c_ulonglong(ns // 100 + _EPOCH_AS_FILETIME)
        return ctypes.byref(v)

    try:
        if not k32.SetFileTime(handle, ft(created), ft(accessed), ft(modified)):
            err = ctypes.get_last_error()
            raise FileTimeError(err, f"Zeiten lassen sich nicht setzen (Windows-Fehler {err})", path)
    finally:
        k32.CloseHandle(handle)


# --- macOS --------------------------------------------------------------------------------------


def _set_macos_created(path: str, created: int) -> None:
    class AttrList(ctypes.Structure):
        _fields_ = [("bitmapcount", ctypes.c_ushort), ("reserved", ctypes.c_uint16),
                    ("commonattr", ctypes.c_uint32), ("volattr", ctypes.c_uint32), ("dirattr", ctypes.c_uint32),
                    ("fileattr", ctypes.c_uint32), ("forkattr", ctypes.c_uint32)]

    class Timespec(ctypes.Structure):
        _fields_ = [("tv_sec", ctypes.c_long), ("tv_nsec", ctypes.c_long)]

    ATTR_BIT_MAP_COUNT = 5
    ATTR_CMN_CRTIME = 0x00000200
    libc = ctypes.CDLL(None, use_errno=True)
    libc.setattrlist.argtypes = [ctypes.c_char_p, ctypes.POINTER(AttrList), ctypes.c_void_p, ctypes.c_size_t,
                                 ctypes.c_ulong]
    attrs = AttrList(ATTR_BIT_MAP_COUNT, 0, ATTR_CMN_CRTIME, 0, 0, 0, 0)
    sec, nsec = divmod(created, NS)
    ts = Timespec(sec, nsec)
    if libc.setattrlist(os.fsencode(path), ctypes.byref(attrs), ctypes.byref(ts), ctypes.sizeof(ts), 0) != 0:
        err = ctypes.get_errno()
        raise FileTimeError(err, f"Erstelldatum lässt sich nicht setzen: {os.strerror(err)}", path)


# --- Genauigkeit -------------------------------------------------------------------------------


def matches(stored: int, wanted: int, which: str) -> bool:
    """Ist ``stored`` die gewünschte Zeit, so genau das Dateisystem sie speichern kann? NTFS und APFS speichern sie genau, HFS+ auf
    1 s; auf exFAT und FAT (USB-Sticks, SD-Karten) rundet Windows auf volle 2 s oder 10 ms, und FAT kennt vom Zugriff nur den Tag.
    Erkannt wird das am runden Wert selbst: das gilt auf jedem System und Laufwerk."""
    diff = abs(stored - wanted)
    if diff <= NS // 1000 or any(diff <= step and stored % step == 0 for step in (NS // 100, NS, 2 * NS)):
        return True
    if which == "accessed" and diff <= 86400 * NS and stored % NS == 0:
        return time.localtime(stored // NS)[3:6] == (0, 0, 0)
    return False
