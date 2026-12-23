"""Prüft vor dem Ändern einer Datei, ob sie gerade beschreibbar ist (PLAN-UEBERTRAGEN.md Abschnitt 6.5).

Windows: Ist die Datei in einem anderen Programm geöffnet (z. B. noch in HandBrake), scheitert ExifTool mit
der irreführenden Meldung „File not found“. Deshalb vorher selbst exklusiv öffnen.
macOS/Linux sperren nicht; dort fragt remmeta das System, ob ein anderes Programm die Datei zum Schreiben geöffnet
hat. Gibt das System keine Auskunft, gilt eine Datei, die sich in den letzten Sekunden geändert hat, als
„wird noch geschrieben“.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import time
from pathlib import Path

RECENT_SECONDS = 5.0

MSG_OPEN = ("Die Datei ist noch in einem anderen Programm geöffnet (z. B. HandBrake). Bitte dort schließen "
            "und erneut versuchen.")
MSG_BUSY = ("Die Datei hat sich gerade eben noch geändert und wird anscheinend noch geschrieben (z. B. von "
            "HandBrake). Bitte warten, bis das Programm fertig ist, und erneut versuchen.")
MSG_READONLY = "Die Datei ist schreibgeschützt."
MSG_DENIED = "Keine Berechtigung, die Datei zu ändern."


def check(path: str | os.PathLike[str], *, recent_seconds: float = RECENT_SECONDS) -> str | None:
    """Gibt eine deutsche Meldung zurück, wenn die Datei jetzt nicht geändert werden kann, sonst ``None``."""
    p = Path(path)
    try:
        st = p.stat()
    except FileNotFoundError:
        return "Die Datei wurde nicht gefunden."
    except OSError as e:
        return f"Die Datei lässt sich nicht lesen: {e.strerror or e}"
    if not stat.S_ISREG(st.st_mode):
        return "Das ist keine normale Datei."
    if sys.platform == "win32":
        if getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_READONLY:
            return MSG_READONLY
        msg = _windows_exclusive(os.fspath(p.absolute()))
        if msg:
            return msg
    else:
        if not os.access(p, os.W_OK):
            return MSG_DENIED
        if not os.access(p.parent, os.W_OK):  # ExifTool legt die Temp-Datei im selben Ordner an
            return "Keine Berechtigung, im Ordner der Datei zu schreiben."
        writing = _open_for_writing(p)
        if writing:
            return MSG_OPEN
        if writing is None and time.time() - st.st_mtime < recent_seconds:
            return MSG_BUSY
    return None


def _open_for_writing(path: Path) -> bool | None:
    """Hat ein anderes Programm die Datei zum Schreiben offen? ``None``: Das System gibt keine Auskunft."""
    if sys.platform == "darwin":
        try:
            proc = subprocess.run(["/usr/sbin/lsof", "-nP", "-w", "-Fpa", "--", os.fspath(path.absolute())],
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=10, check=False)
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.stderr:
            return None
        pid = ""
        for line in proc.stdout.decode("utf-8", "replace").splitlines():  # p<Prozess>, a<r|w|u> je offener Datei
            if line.startswith("p"):
                pid = line[1:]
            elif line in ("aw", "au") and pid != str(os.getpid()):
                return True
        return False
    try:
        target, own = os.path.realpath(path), str(os.getpid())
        for pid in (n for n in os.listdir("/proc") if n.isdigit() and n != own):
            try:
                for fd in os.listdir(f"/proc/{pid}/fd"):
                    if os.readlink(f"/proc/{pid}/fd/{fd}") == target:
                        info = Path(f"/proc/{pid}/fdinfo/{fd}").read_text("ascii")
                        if int(info.split("flags:")[1].split()[0], 8) & (os.O_WRONLY | os.O_RDWR):
                            return True
            except (OSError, IndexError, ValueError):  # fremder oder gerade beendeter Prozess
                continue
        return False
    except OSError:
        return None


def is_locked_error(path: str | os.PathLike[str], message: str) -> bool:
    """ExifTool meldet bei gesperrten Dateien „File not found“, obwohl sie existiert."""
    return "file not found" in message.lower() and Path(path).is_file()


def _windows_exclusive(path: str) -> str | None:
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    GENERIC_READ, GENERIC_WRITE, DELETE = 0x80000000, 0x40000000, 0x00010000
    OPEN_EXISTING = 3
    handle = k32.CreateFileW(path, GENERIC_READ | GENERIC_WRITE | DELETE, 0, None, OPEN_EXISTING, 0, None)
    if handle in (None, wintypes.HANDLE(-1).value):
        err = ctypes.get_last_error()
        if err in (32, 33):  # ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION
            return MSG_OPEN
        if err == 5:  # ERROR_ACCESS_DENIED
            return MSG_DENIED
        return f"Die Datei lässt sich nicht zum Schreiben öffnen (Windows-Fehler {err})."
    k32.CloseHandle(handle)
    return None
