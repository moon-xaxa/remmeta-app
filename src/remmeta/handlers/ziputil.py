"""ZIP-Dateien von Office, OpenDocument usw. lesen und **deterministisch** neu packen (PLAN.md Abschnitt 5.4).

Neu gepackt wird ohne alles, was etwas verraten könnte: feste Zeit (1980-01-01), kein Betriebssystem, keine
Zusatzfelder, kein Kommentar, feste Reihenfolge. Gleiche Teile ergeben immer genau dieselbe Datei.
"""

from __future__ import annotations

import zipfile
from collections.abc import Iterable
from pathlib import Path

from .base import CleanError, Unsupported

MAX_TOTAL = 2 << 30  # entpackt höchstens so viel (Schutz vor ZIP-Bomben)
MAX_ENTRIES = 100_000
_DATE = (1980, 1, 1, 0, 0, 0)


def read(path: Path) -> dict[str, bytes]:
    """Alle Teile (ohne Ordner-Einträge), Name → Inhalt. Bei doppelten Namen gilt der letzte."""
    try:
        with zipfile.ZipFile(path) as zf:
            infos = [i for i in zf.infolist() if not i.is_dir()]
            if any(i.flag_bits & 1 for i in infos):
                raise Unsupported("Passwortgeschützte Datei: bitte zuerst ohne Passwort speichern")
            if len(infos) > MAX_ENTRIES or sum(i.file_size for i in infos) > MAX_TOTAL:
                raise Unsupported("Datei ist entpackt zu groß (mehr als 2 GB)")
            return {i.filename.replace("\\", "/").lstrip("/"): zf.read(i) for i in infos}
    except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, NotImplementedError, RuntimeError, ValueError) as e:
        raise CleanError(f"Datei beschädigt: {e}") from e
    except Exception as e:  # zlib.error u. Ä. aus dem Entpacken
        if isinstance(e, (CleanError, OSError)):
            raise
        raise CleanError(f"Datei beschädigt: {e}") from e


def write(path: Path, parts: dict[str, bytes], *, first: Iterable[str] = (), stored: Iterable[str] = ()) -> None:
    """``first`` steht in dieser Reihenfolge vorn, der Rest nach Namen; ``stored`` bleibt unkomprimiert."""
    head = [n for n in first if n in parts]
    names = head + sorted(n for n in parts if n not in head)
    plain = set(stored)
    with zipfile.ZipFile(path, "w", allowZip64=True) as zf:
        for name in names:
            info = zipfile.ZipInfo(name, _DATE)
            info.create_system = 0
            info.external_attr = 0
            info.compress_type = zipfile.ZIP_STORED if name in plain else zipfile.ZIP_DEFLATED
            zf.writestr(info, parts[name], compresslevel=6)
