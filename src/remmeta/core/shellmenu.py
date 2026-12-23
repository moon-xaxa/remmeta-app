"""Einträge „Mit remmeta anzeigen/bereinigen“ im Rechtsklick-Menü des Windows-Explorers.

Nur Registry-Einträge des eigenen Benutzerkontos (``HKCU\\Software\\Classes``), keine DLL: so greift Smart App Control
nicht, und es braucht keine Administratorrechte. Unter Windows 11 stehen sie unter „Weitere Optionen anzeigen“.
Standard: aus; ein- und ausschalten in den Einstellungen oder mit ``remmeta menu on|off``.

Windows startet den Befehl für jede markierte Datei einzeln (höchstens 15). ``gather`` sammelt sie über eine Pipe, damit
nur ein Fenster aufgeht.
"""

from __future__ import annotations

import getpass
import hashlib
import json
import os
import sys
import time
from pathlib import Path

from ..i18n import tr
from .tools import is_frozen

CLASSES = r"Software\Classes"
_PLACES = ("*", "Directory")  # Dateien, Ordner
_VERBS = {"remmeta.inspect": ("anzeigen", "Mit remmeta anzeigen"), "remmeta.clean": ("bereinigen", "Mit remmeta bereinigen")}
AREAS = ("anzeigen", "bereinigen", "uebertragen")


def supported() -> bool:
    return sys.platform == "win32"


def command(area: str) -> str:
    """Befehlszeile für die Registry. ``-P``: Der Explorer startet im Ordner der Datei; ohne ``-P`` lüde Python von dort
    gleichnamige Module (z. B. eine heruntergeladene ``json.py``)."""
    if is_frozen():
        prog = f'"{sys.executable}"'
    else:
        exe = Path(sys.executable)
        gui = exe.with_name("pythonw.exe")  # ohne Konsolenfenster; remmeta.exe sperrt Smart App Control
        prog = f'"{gui if gui.is_file() else exe}" -P -m remmeta'
    return f'{prog} app --bereich {area} --sammeln "%1"'


def enabled(root: str = CLASSES) -> bool:
    if not supported():
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"{root}\*\shell\remmeta.clean\command"):
            return True
    except OSError:
        return False


def enable(root: str = CLASSES) -> None:
    """Einträge anlegen oder erneuern (Sprache, Speicherort des Programms)."""
    import winreg

    for place in _PLACES:
        for verb, (area, label) in _VERBS.items():
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{root}\{place}\shell\{verb}") as k:
                winreg.SetValueEx(k, "", 0, winreg.REG_SZ, tr(label))
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{root}\{place}\shell\{verb}\command") as k:
                winreg.SetValueEx(k, "", 0, winreg.REG_SZ, command(area))


def disable(root: str = CLASSES) -> None:
    """Nur die eigenen Einträge entfernen."""
    import winreg

    for place in _PLACES:
        for verb in _VERBS:
            for key in (rf"{root}\{place}\shell\{verb}\command", rf"{root}\{place}\shell\{verb}"):
                try:
                    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
                except FileNotFoundError:
                    pass


# --- Mehrere markierte Dateien in ein Fenster ----------------------------------------------------------------


def _pipe_name(area: str) -> str:
    who = hashlib.sha256(f"{getpass.getuser()}|{Path(__file__)}".encode()).hexdigest()[:16]
    return rf"\\.\pipe\remmeta-{area}-{who}"


def gather(paths: list[str], area: str, *, quiet: float = 0.8, longest: float = 6.0, name: str | None = None) -> list[str] | None:
    """Pfade aller gleichzeitig gestarteten Aufrufe sammeln. ``None``: ein anderer Aufruf hat sie übernommen, dieser
    kann sich beenden. Fertig, wenn ``quiet`` Sekunden nichts mehr kommt (höchstens ``longest``)."""
    if not supported():
        return paths
    from multiprocessing.connection import Client, Listener

    paths = [os.path.abspath(p) for p in paths]
    address = name or _pipe_name(area)
    deadline = time.monotonic() + 3
    while True:
        try:
            listener = Listener(address, "AF_PIPE")  # genau einer bekommt die Pipe
            break
        except OSError:
            pass
        try:
            with Client(address, "AF_PIPE") as c:
                c.send_bytes(json.dumps(paths).encode())
                if c.poll(3) and c.recv_bytes() == b"ok":
                    return None
        except (OSError, EOFError):
            pass  # der andere hört gerade auf zu sammeln
        if time.monotonic() > deadline:
            return paths
        time.sleep(0.05)

    import queue
    import threading

    got: queue.Queue[list[str]] = queue.Queue()
    closing = threading.Event()

    def accept() -> None:
        while not closing.is_set():
            try:
                with listener.accept() as c:
                    data = json.loads(c.recv_bytes(1 << 20))
                    if closing.is_set():
                        return  # ohne „ok“: der Aufruf öffnet sein eigenes Fenster
                    if isinstance(data, list) and all(isinstance(x, str) for x in data):
                        got.put(data)
                        c.send_bytes(b"ok")
            except (OSError, EOFError, ValueError):
                continue

    threading.Thread(target=accept, daemon=True).start()
    out, end = list(paths), time.monotonic() + longest
    while (left := end - time.monotonic()) > 0:
        try:
            out += got.get(timeout=min(quiet, left))
        except queue.Empty:
            break
    closing.set()
    try:  # wartenden accept() lösen, damit die Pipe frei wird
        with Client(address, "AF_PIPE") as c:
            c.send_bytes(b"[]")
    except (OSError, EOFError):
        pass
    listener.close()
    while not got.empty():
        out += got.get()
    return sorted(dict.fromkeys(out), key=str.casefold)
