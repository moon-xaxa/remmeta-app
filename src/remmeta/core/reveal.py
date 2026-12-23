"""Eine Datei im Dateimanager zeigen (Explorer, Finder, Linux-Dateimanager) – auf Klick des Nutzers."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def command(path: Path) -> list[str] | str:
    if sys.platform == "win32":
        # als ein Text: explorer erwartet /select,"Pfad" und versteht die übliche Maskierung nicht (in Windows-Pfaden
        # kommen keine Anführungszeichen vor)
        return f'explorer.exe /select,"{path}"'
    if sys.platform == "darwin":
        return ["open", "-R", str(path)]
    return ["dbus-send", "--session", "--print-reply", "--dest=org.freedesktop.FileManager1",
            "/org/freedesktop/FileManager1", "org.freedesktop.FileManager1.ShowItems",
            f"array:string:{path.as_uri().replace(',', '%2C')}", "string:"]


def reveal(path: str | Path) -> bool:
    p = Path(path).absolute()
    if not p.exists():
        return False
    cmd = command(p)
    try:
        if sys.platform == "win32":  # explorer meldet auch bei Erfolg 1: nicht warten
            subprocess.Popen(cmd)
            return True
        if subprocess.run(cmd, capture_output=True, timeout=15).returncode == 0:
            return True
        return sys.platform != "darwin" and subprocess.run(["xdg-open", str(p.parent)], timeout=15).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False
