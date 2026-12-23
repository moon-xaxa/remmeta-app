"""ExifTool im ``-stay_open``-Modus: ein Prozess für viele Dateien.

Befehle gehen zeilenweise (UTF-8) über stdin an ExifTool (``-@ -``); Dateipfade werden dank
``-charset filename=utf8`` auch mit Umlauten und anderen Unicode-Zeichen korrekt gelesen.
"""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

from . import tools

# Für die Anzeige und die Nachkontrolle: alles, auch Duplikate, unbekannte Tags und eingebettete Daten.
READ_ARGS: tuple[str, ...] = ("-j", "-a", "-u", "-G1", "-ee")


class ExifToolError(RuntimeError):
    pass


def _keep_duplicates(pairs: list[tuple[str, object]]) -> dict:
    """JSON-Objekt, bei dem doppelte Schlüssel als „Schlüssel (2)“ erhalten bleiben."""
    out: dict = {}
    for k, v in pairs:
        key, n = k, 1
        while key in out:
            n += 1
            key = f"{k} ({n})"
        out[key] = v
    return out


@dataclass(frozen=True)
class ExifToolResult:
    stdout: str
    stderr: str


_COUNT = re.compile(r"^\s*(\d+) (image files updated|image files created|image files unchanged|"
                    r"files weren't updated due to errors|files weren't created due to errors)")


@dataclass
class WriteResult:
    updated: int = 0
    unchanged: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    stdout: str = ""
    stderr: str = ""

    @property
    def ok(self) -> bool:
        return self.updated > 0 and not self.failed and not self.errors

    @classmethod
    def parse(cls, res: ExifToolResult) -> WriteResult:
        out = cls(stdout=res.stdout, stderr=res.stderr)
        for line in (res.stdout + "\n" + res.stderr).splitlines():
            line = line.strip()
            if m := _COUNT.match(line):
                n, what = int(m.group(1)), m.group(2)
                if what.endswith(("updated", "created")):
                    out.updated = n
                elif what.endswith("unchanged"):
                    out.unchanged = n
                else:
                    out.failed = n
            elif line.startswith("Error"):
                out.errors.append(line.split(":", 1)[-1].strip() if ":" in line else line)
            elif line.startswith("Warning"):
                out.warnings.append(line.split(":", 1)[-1].strip() if ":" in line else line)
        return out


def _reader(stream: IO[bytes], q: queue.Queue[bytes | None]) -> None:
    try:
        for line in iter(stream.readline, b""):
            q.put(line)
    except (OSError, ValueError):
        pass
    finally:
        q.put(None)  # Ende des Datenstroms


class ExifTool:
    """Hält einen ExifTool-Prozess offen. Thread-sicher; startet nach Absturz/Zeitüberschreitung neu.

    >>> with ExifTool() as et:
    ...     meta = et.read("foto.jpg")
    """

    def __init__(self, timeout: float = 60.0) -> None:
        self.timeout = timeout
        self._proc: subprocess.Popen[bytes] | None = None
        self._out: queue.Queue[bytes | None] = queue.Queue()
        self._err: queue.Queue[bytes | None] = queue.Queue()
        self._lock = threading.Lock()
        self._counter = 0

    # --- Prozess ---------------------------------------------------------------------------

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc and self._proc.poll() is None else None

    def start(self) -> None:
        if self._proc and self._proc.poll() is None:
            return
        cmd = [
            *tools.find("exiftool").argv,
            "-config", "",  # keine Konfigurationsdatei des Benutzers laden
            "-stay_open", "True",
            "-@", "-",
            "-common_args", "-charset", "filename=utf8",
        ]
        self._out = queue.Queue()
        self._err = queue.Queue()
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **tools.popen_kwargs(),
        )
        assert self._proc.stdout and self._proc.stderr
        for stream, q in ((self._proc.stdout, self._out), (self._proc.stderr, self._err)):
            threading.Thread(target=_reader, args=(stream, q), daemon=True).start()

    def close(self) -> None:
        with self._lock:
            self._shutdown()

    def _shutdown(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        if proc.poll() is None:
            try:
                assert proc.stdin
                proc.stdin.write(b"-stay_open\nFalse\n")
                proc.stdin.flush()
                proc.stdin.close()
                proc.wait(timeout=5)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                proc.kill()
                proc.wait()
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if stream:
                    stream.close()
            except OSError:
                pass

    def __enter__(self) -> ExifTool:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self._shutdown()
        except (OSError, ValueError, AttributeError, TypeError):  # beim Beenden von Python fehlen schon Module
            pass

    # --- Befehle ---------------------------------------------------------------------------

    def execute(self, *args: str, timeout: float | None = None) -> ExifToolResult:
        """Führt einen ExifTool-Befehl aus (Argumente wie auf der Kommandozeile, ohne Dateinamen-Quoting)."""
        for a in args:
            if "\n" in a or "\r" in a:
                raise ExifToolError(f"Zeilenumbruch in Argument nicht möglich: {a!r}")
        with self._lock:
            self.start()
            proc = self._proc
            assert proc and proc.stdin
            self._counter += 1
            marker = f"{{ready{self._counter}}}"
            lines = [*args, "-echo4", marker, f"-execute{self._counter}"]
            try:
                proc.stdin.write(("\n".join(lines) + "\n").encode("utf-8"))
                proc.stdin.flush()
            except OSError as e:
                self._shutdown()
                raise ExifToolError(f"ExifTool läuft nicht mehr: {e}") from e

            deadline = time.monotonic() + (timeout or self.timeout)
            try:
                stdout = self._collect(self._out, marker, deadline)
                stderr = self._collect(self._err, marker, deadline)
            except ExifToolError:
                self._shutdown()  # Prozess ist in unbekanntem Zustand → beim nächsten Aufruf neu starten
                raise
            return ExifToolResult(stdout, stderr)

    @staticmethod
    def _collect(q: queue.Queue[bytes | None], marker: str, deadline: float) -> str:
        parts: list[bytes] = []
        end = marker.encode("ascii")
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ExifToolError("Zeitüberschreitung bei ExifTool")
            try:
                line = q.get(timeout=remaining)
            except queue.Empty:
                raise ExifToolError("Zeitüberschreitung bei ExifTool") from None
            if line is None:
                raise ExifToolError("ExifTool wurde unerwartet beendet")
            if line.rstrip(b"\r\n") == end:
                return b"".join(parts).decode("utf-8", "replace")
            parts.append(line)

    def version(self) -> str:
        return self.execute("-ver").stdout.strip()

    def read(
        self,
        path: str | os.PathLike[str],
        *,
        args: Sequence[str] = READ_ARGS,
        numeric: bool = False,
        timeout: float | None = None,
    ) -> dict:
        """Liest alle Metadaten einer Datei als dict (Schlüssel ``Gruppe:Tag``, z. B. ``IFD0:Artist``)."""
        p = Path(path).absolute()  # absolut: ein Name wie "-foo" würde sonst als Option gelesen
        if not p.is_file():
            raise ExifToolError(f"Datei nicht gefunden: {p}")
        res = self.execute(*args, *(["-n"] if numeric else []), os.fspath(p), timeout=timeout)
        try:
            data = json.loads(res.stdout, object_pairs_hook=_keep_duplicates) if res.stdout.strip() else []
        except json.JSONDecodeError as e:
            raise ExifToolError(f"Ungültige JSON-Ausgabe von ExifTool: {e}") from e
        if not data:
            raise ExifToolError(res.stderr.strip() or "ExifTool hat nichts geliefert")
        return data[0]

    def write(
        self,
        path: str | os.PathLike[str],
        args: Sequence[str],
        *,
        preserve_mtime: bool = True,
        timeout: float | None = None,
    ) -> WriteResult:
        """Schreibt Metadaten **in die Datei selbst** (atomar: Temp-Datei, Ersetzen erst bei Erfolg).

        Nur für den Bereich „Übertragen“ (PLAN-UEBERTRAGEN.md Abschnitt 2); beim Bereinigen entsteht immer eine
        neue Datei. Große Videos werden dabei komplett umkopiert, deshalb großzügige Zeitgrenze.
        """
        p = Path(path).absolute()
        if not p.is_file():
            raise ExifToolError(f"Datei nicht gefunden: {p}")
        res = self.execute(
            "-overwrite_original",  # nicht _in_place: das wäre nicht atomar
            *(["-P"] if preserve_mtime else []),
            "-api", "LargeFileSupport=1",
            *args,
            os.fspath(p),
            timeout=timeout or max(self.timeout, 1800.0),
        )
        return WriteResult.parse(res)


_shared: ExifTool | None = None
_shared_lock = threading.Lock()


def shared() -> ExifTool:
    """Gemeinsamer Prozess für das ganze Programm (wird beim Beenden aufgeräumt)."""
    global _shared
    with _shared_lock:
        if _shared is None:
            import atexit

            _shared = ExifTool()
            atexit.register(_shared.close)
        return _shared
