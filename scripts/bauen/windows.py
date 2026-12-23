"""Baut das weitergebbare Windows-Programm nach dist/ (Ordner und ZIP).

Aufruf:  .venv\\Scripts\\python scripts/bauen/windows.py [--ohne-zip]

Bewusst kein PyInstaller: Der erzeugt eine eigene, unsignierte EXE, und die sperrt Smart App Control. Stattdessen liegt
das offizielle Python zum Mitliefern bei („embeddable package“, signiert von der Python Software Foundation) und startet
remmeta als normales Paket. Es entsteht keine eigene EXE oder DLL.

    remmeta-<version>-windows-x64/
      remmeta.bat     Start
      python/         offizielles Python
      lib/            Python-Pakete (windows-pakete.txt); einzeln austauschbar, das verlangt die LGPL
      src/remmeta/    das Programm; gleiche Lage zu vendor/ wie im Projekt, darum findet tools.py alles
      vendor/         ExifTool, ffmpeg, Siegfried
      third_party/    Lizenzen
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from fetch_tools import download, extract, sha256_of  # noqa: E402

PLATFORM = "windows-x64"
PACKAGES = Path(__file__).with_name("windows-pakete.txt")
# Muss nicht zur .venv passen: pip holt die Pakete für diese Version. SHA256 von der Download-Seite
# https://www.python.org/downloads/release/python-31411/
PYTHON_VERSION = "3.14.11"
PYTHON_URL = f"https://www.python.org/ftp/python/{PYTHON_VERSION}/python-{PYTHON_VERSION}-embed-amd64.zip"
PYTHON_SHA256 = "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964"

START_BAT = """@echo off
rem Startet remmeta. Dateien und Ordner koennen auf diese Datei gezogen werden.
start "" "%~dp0python\\pythonw.exe" -P -m remmeta app %*
"""

# .NET lädt sonst keine DLLs aus einem heruntergeladenen ZIP (Markierung „aus dem Internet“): das Fenster ginge nicht auf
DOTNET_CONFIG = """<?xml version="1.0" encoding="utf-8"?>
<configuration>
  <runtime>
    <loadFromRemoteSources enabled="true"/>
  </runtime>
</configuration>
"""

LIESMICH = """remmeta {version} für Windows (64 Bit)

Starten:         remmeta.bat doppelklicken. Eine Installation ist nicht nötig.
Kommandozeile:   python\\python.exe -m remmeta --help
Gesperrt?        Smart App Control sperrt heruntergeladene Startdateien. Diesen Ordner löschen, dann
                 Rechtsklick auf die ZIP-Datei > Eigenschaften > „Zulassen“ und neu entpacken.
Entfernen:       Falls eingeschaltet, zuerst in den Einstellungen die Einträge im Rechtsklick-Menü
                 ausschalten. Danach diesen Ordner löschen.
Lizenz:          MIT (LICENSE.txt). Mitgelieferte Programme und Pakete:
                 third_party\\LICENSES.md; dort steht auch, wo die Lizenztexte liegen.

----

remmeta {version} for Windows (64-bit)

Start:           double-click remmeta.bat. No installation needed.
Command line:    python\\python.exe -m remmeta --help
Blocked?         Smart App Control blocks downloaded start files. Delete this folder, then right-click
                 the ZIP file > Properties > "Unblock", and extract it again.
Remove:          If enabled, first turn off the right-click menu entries in the settings.
                 Then delete this folder.
License:         MIT (LICENSE.txt). Bundled programs and packages:
                 third_party\\LICENSES.md; it also says where the license texts are (in German).
"""


def add_python(dest: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="remmeta-bauen-") as tmp:
        archive = Path(tmp) / PYTHON_URL.rsplit("/", 1)[-1]
        print(f"Python {PYTHON_VERSION}: lade {PYTHON_URL}")
        download(PYTHON_URL, archive)
        if (actual := sha256_of(archive)) != PYTHON_SHA256:
            raise RuntimeError(f"SHA256 stimmt nicht für {archive.name}: {actual}")
        extract(archive, dest, strip_top=False)
    # Nur diese Ordner werden durchsucht; PYTHONPATH, Registry und der aktuelle Ordner bleiben außen vor.
    tag = "".join(PYTHON_VERSION.split(".")[:2])
    (dest / f"python{tag}._pth").write_text(f"python{tag}.zip\n.\n..\\lib\n..\\src\n", "utf-8")
    for exe in ("python.exe", "pythonw.exe"):
        (dest / f"{exe}.config").write_text(DOTNET_CONFIG, "utf-8")


def add_packages(dest: Path) -> None:
    pip = [sys.executable, "-m", "pip", "--quiet", "--disable-pip-version-check"]
    pins = [line for line in PACKAGES.read_text("utf-8").splitlines() if line and not line.startswith("#")]
    with tempfile.TemporaryDirectory(prefix="remmeta-pakete-") as tmp:
        # proxy_tools gibt es nur als Quelltext (reines Python); für eine fremde Python-Version nimmt pip nur Wheels
        source = [p for p in pins if p.startswith("proxy_tools==")]
        subprocess.run([*pip, "wheel", "--no-deps", "-w", tmp, *source], check=True)
        subprocess.run([*pip, "install", "--no-deps", "--no-compile", "--only-binary=:all:", "--find-links", tmp,
                        "--platform", "win_amd64", "--python-version", PYTHON_VERSION, "--target", str(dest),
                        "-r", str(PACKAGES)], check=True)
    shutil.rmtree(dest / "bin", ignore_errors=True)  # von pip erzeugte, unsignierte Startprogramme


def compile_all(base: Path) -> None:
    """Vorab übersetzen: schnellerer erster Start. ``-s``: ohne den Pfad dieses Rechners in den .pyc-Dateien;
    ``unchecked-hash``: gilt auch noch, wenn das Entpacken die Dateizeiten ändert."""
    subprocess.run([str(base / "python" / "python.exe"), "-m", "compileall", "-q", "-j", "0", "-s", str(base),
                    "-x", r"olefile2\.py$",  # Python 2, wird nie geladen
                    "--invalidation-mode", "unchecked-hash", str(base / "lib"), str(base / "src")], check=True)


def build() -> Path:
    if sys.platform != "win32":
        raise SystemExit("Bitte unter Windows aufrufen.")
    vendor = ROOT / "vendor" / PLATFORM
    if not vendor.is_dir():
        raise SystemExit("vendor/ fehlt: zuerst `python scripts/fetch_tools.py` ausführen.")
    version = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"]
    base = ROOT / "dist" / f"remmeta-{version}-{PLATFORM}"
    if base.exists():
        shutil.rmtree(base)
    base.mkdir(parents=True)

    no_cache = shutil.ignore_patterns("__pycache__", "*.pyc")
    with ThreadPoolExecutor() as pool:  # voneinander unabhängig
        jobs = [pool.submit(add_python, base / "python"), pool.submit(add_packages, base / "lib"),
                pool.submit(shutil.copytree, vendor, base / "vendor" / PLATFORM),
                pool.submit(shutil.copytree, ROOT / "src" / "remmeta", base / "src" / "remmeta", ignore=no_cache)]
        for job in jobs:
            job.result()
    shutil.copytree(ROOT / "third_party", base / "third_party")
    shutil.copy2(ROOT / "LICENSE", base / "LICENSE.txt")
    (base / "remmeta.bat").write_text(START_BAT, "ascii", newline="\r\n")
    (base / "LIESMICH.txt").write_text(LIESMICH.format(version=version), "utf-8-sig", newline="\r\n")
    # Kennzeichen für tools.is_built()
    (base / "remmeta-build.json").write_text(
        json.dumps({"version": version, "platform": PLATFORM, "python": PYTHON_VERSION}, indent=2), "utf-8")
    compile_all(base)
    return base


def pack(base: Path) -> Path:
    target = base.with_name(base.name + ".zip")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path in sorted(base.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(base.parent))
    target.with_name(target.name + ".sha256").write_text(f"{sha256_of(target)}  {target.name}\n", "ascii")
    return target


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--ohne-zip", action="store_true", help="nur den Ordner bauen")
    args = ap.parse_args()
    base = build()
    size = sum(p.stat().st_size for p in base.rglob("*") if p.is_file())
    print(f"Ordner: {base.relative_to(ROOT)} ({size / 1e6:.0f} MB)")
    if not args.ohne_zip:
        archive = pack(base)
        print(f"ZIP:    {archive.relative_to(ROOT)} ({archive.stat().st_size / 1e6:.0f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
