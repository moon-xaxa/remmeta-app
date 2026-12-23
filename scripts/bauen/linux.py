"""Baut das weitergebbare Linux-Programm (x86-64) nach dist/ (Ordner und .tar.xz).

Aufruf:  python3 scripts/bauen/linux.py [--ohne-archiv]        (unter Linux, glibc ab 2.34)

Aufbau wie beim Windows-Programm (windows.py):

    remmeta-<version>-linux-x64/
      remmeta         Start; mit Argumenten dient es als Kommandozeile
      python/         Python (python-build-standalone)
      lib/            Python-Pakete (linux-pakete.txt); einzeln austauschbar, das verlangt die LGPL
      src/remmeta/    das Programm
      vendor/         ExifTool (läuft mit dem Perl des Systems), ffmpeg, Siegfried
      third_party/    Lizenzen
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from fetch_tools import download, sha256_of  # noqa: E402

PLATFORM = "linux-x64"
PACKAGES = Path(__file__).with_name("linux-pakete.txt")
PYTHON_VERSION = "3.14.11"  # dieselbe Ausgabe wie in macos.py; SHA256 aus dem GitHub-Release
PYTHON_SHORT = "3.14"
_PBS = "20261215"
PYTHON_URL = (f"https://github.com/astral-sh/python-build-standalone/releases/download/{_PBS}/"
              f"cpython-{PYTHON_VERSION}%2B{_PBS}-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz")
PYTHON_SHA256 = "af8720bd1e0d71d84f3da6cbf0d8ac93fc1bc381e868f173c880a3f134bd0b19"
UNUSED = ("test", "idlelib", "tkinter", "turtledemo", "turtle.py", "ensurepip", "pydoc_data", "config-*",
          "lib-dynload/_tkinter*", "EXTERNALLY-MANAGED")

START = """#!/bin/sh
# Startet remmeta: ohne Argumente das Fenster, sonst die Kommandozeile (./remmeta --help).
here=$(dirname "$(readlink -f "$0")")
export PYWEBVIEW_GUI=qt QT_API=pyside6
exec "$here/python/bin/python3" -I -X utf8 -m remmeta "$@"
"""

# Von Qt nur, was das Fenster braucht (qtpy-Module, die pywebview lädt, und deren Bausteine)
QT_MODULES = ("QtCore", "QtDBus", "QtGui", "QtNetwork", "QtPositioning", "QtPrintSupport", "QtQml", "QtQuick", "QtQuickWidgets",
              "QtWebChannel", "QtWebEngineCore", "QtWebEngineWidgets", "QtWidgets")
QT_PLUGINS = ("egldeviceintegrations", "generic", "iconengines", "imageformats", "networkinformation",
              "platforminputcontexts", "platforms", "platformthemes", "tls", "wayland-decoration-client",
              "wayland-graphics-integration-client", "wayland-shell-integration", "xcbglintegrations")


# Braucht Qt auf X11; fehlen auf manchem Desktop und kommen deshalb vom Baurechner mit (alle MIT/X11-Lizenz)
XCB = {"libxcb-cursor.so.0": "libxcb-cursor0", "libxcb-icccm.so.4": "libxcb-icccm4", "libxcb-image.so.0": "libxcb-image0",
       "libxcb-keysyms.so.1": "libxcb-keysyms1", "libxcb-render-util.so.0": "libxcb-render-util0",
       "libxcb-shape.so.0": "libxcb-shape0", "libxcb-util.so.1": "libxcb-util1"}
SYSTEM_LIBS = Path("/usr/lib/x86_64-linux-gnu")


def run(*cmd: str | Path) -> None:
    subprocess.run([str(c) for c in cmd], check=True)


def add_python(base: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="remmeta-bauen-") as tmp:
        archive = Path(tmp) / "python.tar.gz"
        print(f"Python {PYTHON_VERSION}: lade {PYTHON_URL}")
        download(PYTHON_URL, archive)
        if (actual := sha256_of(archive)) != PYTHON_SHA256:
            raise RuntimeError(f"SHA256 stimmt nicht für Python: {actual}")
        run("tar", "-xzf", archive, "-C", base)


def add_packages(base: Path) -> None:
    """Mit dem pip des mitgelieferten Python; danach Python verkleinern (auch pip selbst)."""
    python = base / "python" / "bin" / "python3"
    run(python, "-m", "pip", "install", "-q", "--disable-pip-version-check", "--no-deps", "--no-compile",
        "--only-binary=:all:", "--no-binary=proxy_tools", "--target", base / "lib", "-r", PACKAGES)
    shutil.rmtree(base / "lib" / "bin", ignore_errors=True)
    trim_qt(base / "lib")
    home = base / "python"
    stdlib = home / "lib" / f"python{PYTHON_SHORT}"
    for path in [p for pattern in UNUSED for p in stdlib.glob(pattern)] + [
            stdlib / "site-packages", home / "include", home / "share", home / "lib" / "pkgconfig",
            *home.glob("lib/tcl*"), *home.glob("lib/tk*"), *home.glob("lib/itcl*"), *home.glob("lib/thread*"),
            *home.glob("lib/libtcl*"), *home.glob("lib/libtk*"),
            *home.glob("lib/libpython*")]:  # steckt schon in bin/python3.14
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
    for path in (home / "bin").iterdir():
        if path.name not in ("python3", f"python{PYTHON_SHORT}"):
            path.unlink()
    (stdlib / "site-packages").mkdir()
    (stdlib / "site-packages" / "remmeta.pth").write_text("../../../../lib\n../../../../src\n", "ascii")


def add_xcb(base: Path) -> None:
    target = base / "lib" / "PySide6" / "Qt" / "lib"
    texts = []
    for name, package in XCB.items():
        shutil.copyfile(SYSTEM_LIBS / name, target / name)
        texts.append(f"===== {name} =====\n\n" + Path("/usr/share/doc", package, "copyright").read_text("utf-8"))
    (base / "third_party" / "licenses" / "xcb-LICENSES.txt").write_text("\n\n".join(texts), "utf-8")


def needed(path: Path) -> list[str]:
    from elftools.elf.elffile import ELFFile

    with path.open("rb") as f:
        dynamic = ELFFile(f).get_section_by_name(".dynamic")
        return [t.needed for t in dynamic.iter_tags("DT_NEEDED")] if dynamic else []


def trim_qt(lib: Path) -> None:
    """Alles löschen, was von QT_MODULES und QT_PLUGINS aus nicht erreichbar ist."""
    sys.path.insert(0, str(lib))  # pyelftools aus den Paketen
    sys.dont_write_bytecode = True
    base = lib / "PySide6"
    qt = base / "Qt"
    for path in base.iterdir():
        module = path.name.split(".")[0]
        keep = path == qt or path.suffix == ".py" or path.name.startswith("lib") and ".so" in path.name or \
            path.name.endswith(".abi3.so") and module in QT_MODULES or path.name == "support"
        if not keep:
            shutil.rmtree(path) if path.is_dir() else path.unlink()
    for path in qt.iterdir():
        if path.name not in ("lib", "libexec", "plugins", "resources", "translations"):
            shutil.rmtree(path) if path.is_dir() else path.unlink()
    for path in (qt / "plugins").iterdir():
        if path.name not in QT_PLUGINS:
            shutil.rmtree(path)
    for path in (qt / "libexec").iterdir():
        if path.name != "QtWebEngineProcess":
            path.unlink()
    for pattern in ("*.debug.*", "qtwebengine_devtools_resources.pak"):
        for path in (qt / "resources").glob(pattern):
            path.unlink()
    for path in (qt / "translations").rglob("*"):
        if path.is_file() and path.name not in ("qtbase_de.qm", "qtbase_en.qm", "de.pak", "en-US.pak"):
            path.unlink()

    libs = {p.name: p for p in [*(qt / "lib").iterdir(), *base.glob("lib*.so*")]}
    todo = [*base.glob("*.abi3.so"), *(qt / "plugins").rglob("*.so"), qt / "libexec" / "QtWebEngineProcess"]
    used: set[Path] = set()
    while todo:
        path = todo.pop()
        if path in used:
            continue
        used.add(path)
        if path.is_symlink():
            todo.append(path.parent / path.readlink())
            continue
        todo += [libs[name] for name in needed(path) if name in libs]
    for path in libs.values():
        if path not in used:
            path.unlink()


def compile_all(base: Path) -> None:
    """Siehe windows.py: schnellerer Start, ohne Pfade dieses Rechners, unabhängig von Dateizeiten."""
    run(base / "python" / "bin" / "python3", "-I", "-m", "compileall", "-f", "-q", "-j", "0", "-s", base, "-x", r"olefile2\.py$",
        "--invalidation-mode", "unchecked-hash", base / "python" / "lib", base / "lib", base / "src")


def check_no_local_paths(base: Path) -> None:
    needles = {str(ROOT).encode(), str(Path.home()).encode() + b"/"}
    vendor = base / "vendor"  # unverändert übernommen; Siegfried wurde selbst auf so einem Rechner gebaut
    bad = [p for p in base.rglob("*") if p.is_file() and not p.is_relative_to(vendor) and any(n in p.read_bytes() for n in needles)]
    if bad:
        raise SystemExit("Pfade dieses Rechners in: " + ", ".join(str(p.relative_to(base)) for p in bad[:5]))


def build() -> Path:
    if sys.platform != "linux":
        raise SystemExit("Bitte unter Linux aufrufen.")
    vendor = ROOT / "vendor" / PLATFORM
    if not vendor.is_dir():
        raise SystemExit("vendor/ fehlt: zuerst `python scripts/fetch_tools.py` ausführen.")
    version = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"]
    base = ROOT / "dist" / f"remmeta-{version}-{PLATFORM}"
    if base.exists():
        shutil.rmtree(base)
    base.mkdir(parents=True)

    no_cache = shutil.ignore_patterns("__pycache__", "*.pyc")
    with ThreadPoolExecutor() as pool:
        jobs = [pool.submit(lambda: (add_python(base), add_packages(base))),
                pool.submit(shutil.copytree, vendor, base / "vendor" / PLATFORM, ignore=shutil.ignore_patterns("t", "html")),
                pool.submit(shutil.copytree, ROOT / "src" / "remmeta", base / "src" / "remmeta", ignore=no_cache),
                pool.submit(shutil.copytree, ROOT / "third_party", base / "third_party")]
        for job in jobs:
            job.result()
    add_xcb(base)
    shutil.copy2(ROOT / "LICENSE", base / "LICENSE.txt")
    (base / "remmeta").write_text(START, "utf-8")
    (base / "remmeta").chmod(0o755)
    # Kennzeichen für tools.is_built()
    (base / "remmeta-build.json").write_text(
        json.dumps({"version": version, "platform": PLATFORM, "python": PYTHON_VERSION}, indent=2), "utf-8")
    compile_all(base)
    check_no_local_paths(base)
    return base


def pack(base: Path) -> Path:
    target = base.with_name(base.name + ".tar.xz")

    def neutral(info: tarfile.TarInfo) -> tarfile.TarInfo:
        info.uid = info.gid = 0
        info.uname = info.gname = "root"
        return info

    raw = target.with_suffix("")
    with tarfile.open(raw, "w") as tf:
        tf.add(base, base.name, filter=neutral)
    run("xz", "-T0", "-6", "--force", raw)
    target.with_name(target.name + ".sha256").write_text(f"{sha256_of(target)}  {target.name}\n", "ascii")
    return target


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--ohne-archiv", action="store_true", help="nur den Ordner bauen")
    args = ap.parse_args()
    os.umask(0o022)
    base = build()
    size = sum(p.stat().st_size for p in base.rglob("*") if p.is_file() and not p.is_symlink())
    print(f"Ordner: {base.relative_to(ROOT)} ({size / 1e6:.0f} MB)")
    if not args.ohne_archiv:
        archive = pack(base)
        print(f"Archiv: {archive.relative_to(ROOT)} ({archive.stat().st_size / 1e6:.0f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
