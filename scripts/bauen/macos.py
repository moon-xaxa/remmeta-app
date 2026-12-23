"""Baut die weitergebbare macOS-App (Apple-Chips) nach dist/: ``remmeta.app`` und daraus ein ZIP.

Aufruf:  python scripts/bauen/macos.py [--ohne-zip]        (auf einem Mac mit Xcode-Befehlszeilenwerkzeugen)

Aufbau wie beim Windows-Programm (windows.py), ohne PyInstaller:

    remmeta.app/Contents/
      MacOS/remmeta        kleines Startprogramm (macos_start.c); mit Argumenten dient es als Kommandozeile
      Frameworks/          Python-Bibliothek
      Resources/python/    Standardbibliothek
      Resources/lib/       Python-Pakete (macos-pakete.txt); einzeln austauschbar, das verlangt die LGPL
      Resources/src/       das Programm
      Resources/vendor/    ExifTool (läuft mit dem Perl des Systems), ffmpeg, Siegfried
      Resources/third_party/  Lizenzen

Die App ist nur „ad hoc“ signiert (kein Apple-Entwicklerkonto): Beim ersten Start muss man sie in den
Systemeinstellungen unter „Datenschutz & Sicherheit“ erlauben.
"""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from fetch_tools import download, sha256_of  # noqa: E402

PLATFORM = "macos-arm64"
MIN_MACOS = "15.0"  # so verlangt es pikepdf
PACKAGES = Path(__file__).with_name("macos-pakete.txt")
START_C = Path(__file__).with_name("macos_start.c")
ICON = Path(__file__).with_name("remmeta.icns")  # erzeugt von icon.py
# Von python.org gibt es für macOS nur ein Installationsprogramm; python-build-standalone ist dasselbe Python zum
# Mitliefern. SHA256 aus dem GitHub-Release.
PYTHON_VERSION = "3.14.11"
PYTHON_SHORT = "3.14"
_PBS = "20261215"
PYTHON_URL = (f"https://github.com/astral-sh/python-build-standalone/releases/download/{_PBS}/"
              f"cpython-{PYTHON_VERSION}%2B{_PBS}-aarch64-apple-darwin-install_only_stripped.tar.gz")
PYTHON_SHA256 = "31560ea435133f1f81691492e56a84471e618ce242a835eb87e24c79c57c993c"
# Aus der Standardbibliothek nicht gebraucht
UNUSED = ("test", "idlelib", "tkinter", "turtledemo", "turtle.py", "ensurepip", "site-packages", "pydoc_data",
          f"config-{PYTHON_SHORT}-darwin", "lib-dynload/_tkinter*", "EXTERNALLY-MANAGED")

# Fragt macOS nach dem Zugriff auf diese Ordner, steht dieser Grund dabei.
FOLDER_KEYS = ("NSDesktopFolderUsageDescription", "NSDocumentsFolderUsageDescription",
               "NSDownloadsFolderUsageDescription", "NSRemovableVolumesUsageDescription",
               "NSNetworkVolumesUsageDescription")
FOLDER_TEXT = {"en": "remmeta reads the files you choose and saves cleaned copies next to them.",
               "de": "remmeta liest die von dir gewählten Dateien und legt bereinigte Kopien daneben ab."}


def run(*cmd: str | Path) -> None:
    # uv und clang richten sich danach: keine Pakete, die ein neueres macOS verlangen
    subprocess.run([str(c) for c in cmd], check=True, env=os.environ | {"MACOSX_DEPLOYMENT_TARGET": MIN_MACOS})


def add_python(contents: Path, sdk: Path) -> None:
    """Python nach ``sdk`` entpacken (Header zum Bauen), Bibliothek und Module in die App."""
    archive = sdk / "python.tar.gz"
    print(f"Python {PYTHON_VERSION}: lade {PYTHON_URL}")
    download(PYTHON_URL, archive)
    if (actual := sha256_of(archive)) != PYTHON_SHA256:
        raise RuntimeError(f"SHA256 stimmt nicht für Python: {actual}")
    run("/usr/bin/tar", "-xzf", archive, "-C", sdk)
    stdlib = contents / "Resources" / "python" / "lib" / f"python{PYTHON_SHORT}"
    shutil.copytree(sdk / "python" / "lib" / f"python{PYTHON_SHORT}", stdlib,
                    ignore=shutil.ignore_patterns("__pycache__"))
    for pattern in UNUSED:
        for path in stdlib.glob(pattern):
            shutil.rmtree(path) if path.is_dir() else path.unlink()
    dylib = contents / "Frameworks" / f"libpython{PYTHON_SHORT}.dylib"
    dylib.parent.mkdir(parents=True)
    shutil.copy2(sdk / "python" / "lib" / dylib.name, dylib)
    run("install_name_tool", "-id", f"@rpath/{dylib.name}", dylib)


def compile_start(target: Path, sdk_python: Path, frameworks: Path, *flags: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    run("clang", "-O2", "-Wall", "-arch", "arm64", f"-mmacosx-version-min={MIN_MACOS}", f'-DPYVER="{PYTHON_SHORT}"', *flags,
        "-I", sdk_python / "include" / f"python{PYTHON_SHORT}", START_C, "-L", frameworks, f"-lpython{PYTHON_SHORT}",
        "-o", target)


def add_packages(dest: Path) -> None:
    uv = shutil.which("uv")  # ein mit uv angelegtes venv hat kein pip
    if uv:
        # --no-binary: proxy_tools gibt es nur als Quelltext (reines Python)
        run(uv, "pip", "install", "-q", "--no-deps", "--only-binary", ":all:", "--no-binary", "proxy_tools", "--python-version",
            PYTHON_SHORT, "--python-platform", "aarch64-apple-darwin", "--target", dest, "-r", PACKAGES)
    else:
        run(sys.executable, "-m", "pip", "install", "-q", "--no-deps", "--no-compile", "--only-binary=:all:",
            "--no-binary=proxy_tools", "--target", dest, "-r", PACKAGES)
    shutil.rmtree(dest / "bin", ignore_errors=True)
    for lock in dest.glob(".lock"):
        lock.unlink()


def write_info(contents: Path, version: str) -> None:
    info = {"CFBundleIdentifier": "io.github.moon-xaxa.remmeta", "CFBundleName": "remmeta",
            "CFBundleDisplayName": "remmeta", "CFBundleExecutable": "remmeta", "CFBundlePackageType": "APPL",
            "CFBundleIconFile": ICON.name,
            "CFBundleInfoDictionaryVersion": "6.0", "CFBundleShortVersionString": version, "CFBundleVersion": version,
            "CFBundleDevelopmentRegion": "en", "CFBundleLocalizations": ["en", "de"],
            "LSMinimumSystemVersion": MIN_MACOS, "LSArchitecturePriority": ["arm64"],
            "LSApplicationCategoryType": "public.app-category.utilities", "NSHighResolutionCapable": True,
            "NSHumanReadableCopyright": "MIT License", **dict.fromkeys(FOLDER_KEYS, FOLDER_TEXT["en"])}
    (contents / "Info.plist").write_bytes(plistlib.dumps(info))
    shutil.copy2(ICON, contents / "Resources" / ICON.name)
    for lang, text in FOLDER_TEXT.items():
        folder = contents / "Resources" / f"{lang}.lproj"
        folder.mkdir(parents=True)
        (folder / "InfoPlist.strings").write_bytes(plistlib.dumps(dict.fromkeys(FOLDER_KEYS, text)))


def is_macho(path: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    with path.open("rb") as f:
        return f.read(4) in (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe")


def sign(app: Path) -> None:
    inner = [p for p in app.rglob("*") if is_macho(p) and p.parent.name != "MacOS"]
    for target in (inner, [app]):
        done = subprocess.run(["codesign", "--force", "--sign", "-", *map(str, target)], capture_output=True, text=True)
        if done.returncode:
            raise SystemExit(done.stderr)
    run("codesign", "--verify", "--deep", "--strict", app)


def check_no_local_paths(app: Path) -> None:
    # auf einem Rechner von GitHub ist nur der Projektordner aussagekräftig: Dort wurden auch die fremden Pakete gebaut
    needles = {str(ROOT).encode()} | (set() if os.environ.get("CI") else {str(Path.home()).encode()})
    bad = [p for p in app.rglob("*") if p.is_file() and any(n in p.read_bytes() for n in needles)]
    if bad:
        raise SystemExit("Pfade dieses Rechners in: " + ", ".join(str(p.relative_to(app)) for p in bad[:5]))


def build() -> Path:
    if sys.platform != "darwin":
        raise SystemExit("Bitte auf einem Mac aufrufen.")
    vendor = ROOT / "vendor" / PLATFORM
    for need in ("exiftool/exiftool", "ffmpeg/bin/ffmpeg", "siegfried/sf"):
        if not (vendor / need).is_file():
            raise SystemExit(f"{need} fehlt: zuerst scripts/fetch_tools.py und scripts/bauen/macos_ffmpeg.sh ausführen.")
    version = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"]
    app = ROOT / "dist" / f"remmeta-{version}-{PLATFORM}" / "remmeta.app"
    if app.exists():
        shutil.rmtree(app)
    contents = app / "Contents"
    res = contents / "Resources"
    res.mkdir(parents=True)

    no_cache = shutil.ignore_patterns("__pycache__", "*.pyc")
    with tempfile.TemporaryDirectory(prefix="remmeta-bauen-") as tmp, ThreadPoolExecutor() as pool:
        sdk = Path(tmp)
        jobs = [pool.submit(add_python, contents, sdk), pool.submit(add_packages, res / "lib"),
                pool.submit(shutil.copytree, vendor, res / "vendor" / PLATFORM,
                            ignore=shutil.ignore_patterns("t", "html")),  # Tests und Handbuch von ExifTool
                pool.submit(shutil.copytree, ROOT / "src" / "remmeta", res / "src" / "remmeta", ignore=no_cache),
                pool.submit(shutil.copytree, ROOT / "third_party", res / "third_party")]
        for job in jobs:
            job.result()
        frameworks = contents / "Frameworks"
        compile_start(contents / "MacOS" / "remmeta", sdk / "python", frameworks,
                      "-Wl,-rpath,@executable_path/../Frameworks")
        # Nur für die Tests, neben der App: Python mit genau ihren Paketen (tests_parallel.py --programm)
        compile_start(app.parent / "pruefung" / "python", sdk / "python", frameworks,
                      f'-DPRUEFUNG="{res}"', f"-Wl,-rpath,{frameworks}")
    shutil.copy2(ROOT / "LICENSE", res / "LICENSE.txt")
    write_info(contents, version)
    # Kennzeichen für tools.is_built()
    (res / "remmeta-build.json").write_text(
        json.dumps({"version": version, "platform": PLATFORM, "python": PYTHON_VERSION}, indent=2), "utf-8")
    # Vorab übersetzen (siehe windows.py): die App darf später nichts in sich selbst schreiben
    run(app.parent / "pruefung" / "python", "-m", "compileall", "-q", "-j", "0", "-s", res, "-x", r"olefile2\.py$",
        "--invalidation-mode", "unchecked-hash", res / "python", res / "lib", res / "src")
    check_no_local_paths(app)
    sign(app)
    return app


def pack(app: Path) -> Path:
    target = app.parents[1] / (app.parent.name + ".zip")
    target.unlink(missing_ok=True)
    run("ditto", "-c", "-k", "--norsrc", "--noextattr", "--noacl", "--keepParent", app, target)
    target.with_name(target.name + ".sha256").write_text(f"{sha256_of(target)}  {target.name}\n", "ascii")
    return target


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--ohne-zip", action="store_true", help="nur die App bauen")
    args = ap.parse_args()
    app = build()
    size = sum(p.stat().st_size for p in app.rglob("*") if p.is_file() and not p.is_symlink())
    print(f"App: {app.relative_to(ROOT)} ({size / 1e6:.0f} MB)")
    if not args.ohne_zip:
        archive = pack(app)
        print(f"ZIP: {archive.relative_to(ROOT)} ({archive.stat().st_size / 1e6:.0f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
