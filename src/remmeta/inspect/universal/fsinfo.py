"""Dateisystem: Größe, Zeiten, Attribute, Besitzer, Dateisystem des Laufwerks."""

from __future__ import annotations

import datetime as dt
import os
import stat
import sys
from pathlib import Path

from .. import fmt
from ..base import Context, FileInput
from ..model import RISK_INFO, AnalyzerResult

GROUP = "Datei"

_WIN_ATTRS = [
    (stat.FILE_ATTRIBUTE_READONLY if hasattr(stat, "FILE_ATTRIBUTE_READONLY") else 0x1, "schreibgeschützt"),
    (0x2, "versteckt"), (0x4, "System"), (0x20, "Archiv"), (0x100, "temporär"), (0x200, "Sparse"),
    (0x400, "Verknüpfungspunkt (Reparse)"), (0x800, "komprimiert"), (0x1000, "offline"),
    (0x2000, "nicht indiziert"), (0x4000, "verschlüsselt (EFS)"), (0x80000, "angeheftet (OneDrive)"),
    (0x100000, "nicht angeheftet (OneDrive)"), (0x400000, "Cloud-Platzhalter (wird bei Zugriff geladen)"),
]
_MAC_FLAGS = [(0x8000, "versteckt (UF_HIDDEN)"), (0x2, "unveränderlich (uchg)"), (0x20, "nur anhängen"),
              (0x40000000, "komprimiert (HFS+)"), (0x20000, "Dataless (iCloud)")]


def fmt_time(ts: float | None) -> str | None:
    if ts is None:
        return None
    try:
        return fmt.date(dt.datetime.fromtimestamp(ts).astimezone().isoformat(sep=" ", timespec="seconds"))
    except (OverflowError, OSError, ValueError):
        return str(ts)


def human_size(n: int) -> str:
    return fmt.size(n)


def _windows_owner(path: Path) -> str | None:
    import ctypes
    from ctypes import wintypes

    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    sid = ctypes.c_void_p()
    sd = ctypes.c_void_p()
    rc = advapi.GetNamedSecurityInfoW(ctypes.c_wchar_p(str(path)), 1, 1, ctypes.byref(sid), None, None, None,
                                      ctypes.byref(sd))
    if rc != 0 or not sid:
        return None
    try:
        name = ctypes.create_unicode_buffer(256)
        domain = ctypes.create_unicode_buffer(256)
        n1, n2 = wintypes.DWORD(256), wintypes.DWORD(256)
        use = wintypes.DWORD()
        if advapi.LookupAccountSidW(None, sid, name, ctypes.byref(n1), domain, ctypes.byref(n2), ctypes.byref(use)):
            return f"{domain.value}\\{name.value}" if domain.value else name.value
        return None
    finally:
        kernel.LocalFree(sd)


def windows_filesystem(path: Path) -> str | None:
    import ctypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    root = ctypes.create_unicode_buffer(300)
    if not kernel.GetVolumePathNameW(ctypes.c_wchar_p(str(path)), root, 300):
        return None
    fs = ctypes.create_unicode_buffer(64)
    if kernel.GetVolumeInformationW(root, None, 0, None, None, None, fs, 64):
        return f"{fs.value} ({root.value})"
    return None


class FsInfo:
    name = "Dateisystem"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.is_top  # eingebettete Dateien haben keine eigenen Dateisystem-Infos

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        st = os.stat(f.path)
        r.add(GROUP, "Name", f.path.name)
        r.add(GROUP, "Ordner", str(f.path.parent))
        r.add(GROUP, "Größe", human_size(st.st_size))
        birth = getattr(st, "st_birthtime", None)
        if birth is None and sys.platform == "win32":
            birth = st.st_ctime
        r.add(GROUP, "Erstellt", fmt_time(birth), risk=RISK_INFO, note="Zeitpunkt, an dem die Datei hier entstand")
        r.add(GROUP, "Geändert", fmt_time(st.st_mtime), risk=RISK_INFO)
        r.add(GROUP, "Letzter Zugriff", fmt_time(st.st_atime), risk=RISK_INFO)
        if sys.platform != "win32":
            r.add(GROUP, "Metadaten geändert (ctime)", fmt_time(st.st_ctime))
        if sys.platform == "win32":
            attrs = getattr(st, "st_file_attributes", 0)
            names = [label for bit, label in _WIN_ATTRS if attrs & bit]
            r.add(GROUP, "Attribute", ", ".join(names) or "keine", key=f"0x{attrs:X}")
            fs = None
            try:
                fs = windows_filesystem(f.path)
            except OSError:
                pass
            try:
                owner = _windows_owner(f.path) if fs is None or fs.startswith(("NTFS", "ReFS")) else None
                if owner:  # FAT/exFAT kennen keine Besitzer
                    r.add(GROUP, "Besitzer", owner, risk=RISK_INFO)
            except OSError:
                pass
            if fs:
                r.add(GROUP, "Dateisystem", fs, note="" if fs.startswith("NTFS") else "ADS gibt es nur auf NTFS")
        else:
            r.add(GROUP, "Rechte", stat.filemode(st.st_mode))
            try:
                import grp
                import pwd

                r.add(GROUP, "Besitzer", f"{pwd.getpwuid(st.st_uid).pw_name} ({st.st_uid})", risk=RISK_INFO)
                r.add(GROUP, "Gruppe", f"{grp.getgrgid(st.st_gid).gr_name} ({st.st_gid})")
            except (KeyError, ImportError):
                r.add(GROUP, "Besitzer", f"UID {st.st_uid}, GID {st.st_gid}")
            flags = getattr(st, "st_flags", 0)
            if flags:
                names = [label for bit, label in _MAC_FLAGS if flags & bit]
                r.add(GROUP, "Flags", ", ".join(names) or f"0x{flags:X}")
            if st.st_nlink > 1:
                r.add(GROUP, "Harte Links", st.st_nlink)
        return r
