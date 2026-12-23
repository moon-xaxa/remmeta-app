"""Ganze Testsuite in mehreren Prozessen (nach Dateien aufgeteilt, jede mit eigenem Temp-Ordner).

    .venv\\Scripts\\python scripts/pruefung/tests_parallel.py [--prozesse 8] [--programm ORDNER] [pytest-Pfade …]

``--programm``: statt der .venv das gebaute Programm prüfen (Ordner in dist/ aus ``scripts/bauen/windows.py``,
``macos.py`` oder ``linux.py``).

Die drei Selbsttests im echten Fenster laufen hier nicht mit (Fenster stören sich gegenseitig); danach einzeln starten:

    .venv\\Scripts\\python -m pytest -q tests -k window_selftest
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


# Das gebaute Programm hat kein pytest: nur dessen Pakete aus der .venv zulassen, damit fehlende Pakete auffallen
_BUILT = """
import importlib.machinery, sys
DEV = {"pytest", "_pytest", "py", "pluggy", "iniconfig", "pygments", "colorama"}
class Dev:
    @staticmethod
    def find_spec(name, path=None, target=None):
        if path is None and name in DEV:
            return importlib.machinery.PathFinder.find_spec(name, [SITE])
sys.meta_path.append(Dev)
import pytest, remmeta
assert remmeta.__file__.startswith(PROGRAM), remmeta.__file__
sys.exit(pytest.main(sys.argv[1:]))
"""


def pytest_cmd() -> list[str]:
    if PROGRAM is None:
        return [sys.executable, "-m", "pytest"]
    import pytest

    site = str(Path(pytest.__file__).parents[1])
    python = PROGRAM / {"win32": "python/python.exe", "darwin": "pruefung/python"}.get(sys.platform, "python/bin/python3")
    return [str(python), "-c", _BUILT.replace("SITE", repr(site)).replace("PROGRAM", repr(str(PROGRAM)))]


PROGRAM: Path | None = None


def run(target: list[str], gui: bool = False) -> tuple[str, float, str]:
    env = os.environ | ({} if gui else {"REMMETA_NO_GUI": "1"})
    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix="remmeta-pytest-", ignore_cleanup_errors=True) as td:
        p = subprocess.run([*pytest_cmd(), "-q", "-p", "no:cacheprovider", f"--basetemp={td}/t", *target],
                           cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return target[0], time.time() - t0, p.stdout + p.stderr


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("pfade", nargs="*")
    ap.add_argument("--prozesse", type=int, default=8)
    ap.add_argument("--programm", type=Path)
    a = ap.parse_args()
    global PROGRAM
    PROGRAM = a.programm and a.programm.resolve()
    files = [str(f.relative_to(ROOT)) for p in (a.pfade or ["tests"]) for f in
             ([ROOT / p] if (ROOT / p).is_file() else sorted((ROOT / p).rglob("test_*.py")))]
    files.sort(key=lambda f: -(ROOT / f).stat().st_size)  # große zuerst, dann füllen kleine die Lücken
    t0, total, bad = time.time(), {}, []
    with ThreadPoolExecutor(a.prozesse) as pool:
        for name, sec, out in pool.map(lambda f: run([f]), files):
            last = out.strip().splitlines()[-1] if out.strip() else "keine Ausgabe"
            for n, what in re.findall(r"(\d+) (passed|failed|skipped|errors?)", last):
                total[what] = total.get(what, 0) + int(n)
            if sec > 40:
                print(f"langsam: {name} {sec:.0f} s")
            if "failed" in last or "error" in last or "passed" not in last and "skipped" not in last:
                bad += re.findall(r"^(?:FAILED|ERROR) .*", out, re.M) or [f"{name}: {last}"]
    print(f"{total} in {time.time() - t0:.0f} s")
    print("\n".join(bad))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
