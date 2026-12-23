"""Lädt die externen Programme in fester Version nach vendor/<plattform>/ und prüft SHA256.

Aufruf:  python scripts/fetch_tools.py [--platform windows-x64|macos-arm64|linux-x64] [--force]

Die Programme werden nicht ins Git eingecheckt (vendor/ ist in .gitignore).
Neue Version eintragen: URL und SHA256 in TOOLS ändern (SHA256 aus der offiziellen Prüfsummenliste
bzw. dem GitHub-Release übernehmen, nicht selbst aus dem Download berechnen).
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import platform
import shutil
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent
VENDOR = ROOT / "vendor"


@dataclass(frozen=True)
class Download:
    url: str
    sha256: str
    # Dateiname des Archivs, falls die URL nicht darauf endet (SourceForge: ".../download").
    filename: str = ""
    # Oberste Verzeichnisebene im Archiv weglassen (z. B. "exiftool-13.68_64/").
    strip_top: bool = True
    # Umbenennungen nach dem Entpacken, relativ zum Tool-Ordner.
    rename: dict[str, str] = field(default_factory=dict)
    # Nur diese Einträge entpacken (fnmatch-Muster, relativ nach strip_top); leer = alles.
    keep: tuple[str, ...] = ()


@dataclass(frozen=True)
class Tool:
    name: str
    version: str
    license: str
    downloads: dict[str, Download]  # Plattform -> Download


EXIFTOOL_VERSION = "13.68"
FFMPEG_TAG = "autobuild-2026-11-30-12-45"  # Monatsbuild von BtbN, wird ca. 2 Jahre aufbewahrt
# Statischer Build: Die DLLs des "shared"-Builds blockiert die Windows-Smart-App-Control.
FFMPEG_NAME = "ffmpeg-n9.1-7-gb19b76de55-win64-lgpl-9.1"
_FFMPEG_LIBS = ("libavcodec.so.63.24.100", "libavdevice.so.63.5.100", "libavfilter.so.12.8.100",
                "libavformat.so.63.16.100", "libavutil.so.61.19.100", "libswresample.so.7.6.100", "libswscale.so.10.5.100")
SIEGFRIED_VERSION = "1.11.9"
_SF = SIEGFRIED_VERSION.replace(".", "-")

# exiftool.org verlinkt die Downloads auf SourceForge (dort bleiben auch ältere Versionen liegen).
_SOURCEFORGE = "https://sourceforge.net/projects/exiftool/files/{}/download"

_EXIFTOOL_PERL = Download(
    url=_SOURCEFORGE.format(f"Image-ExifTool-{EXIFTOOL_VERSION}.tar.gz"),
    filename=f"Image-ExifTool-{EXIFTOOL_VERSION}.tar.gz",
    sha256="5924f8d1c12f1ac2327eaa0fc59516506d3ae14fdaf5e691b025a0946c2453ef",
)
_SIEGFRIED_MAC = Download(
    url=f"https://github.com/richardlehane/siegfried/releases/download/v{SIEGFRIED_VERSION}/siegfried_{_SF}_mac64_static.zip",
    sha256="21d4255651de27ab70c58e1c8211ca465c440df7776fd789b626b0ca6e114201",
    strip_top=False,
)

TOOLS: list[Tool] = [
    Tool(
        name="exiftool",
        version=EXIFTOOL_VERSION,
        license="Perl Artistic License oder GPL (wie Perl selbst)",
        downloads={
            "windows-x64": Download(
                url=_SOURCEFORGE.format(f"exiftool-{EXIFTOOL_VERSION}_64.zip"),
                filename=f"exiftool-{EXIFTOOL_VERSION}_64.zip",
                sha256="5a8826d52ecbf52147ad97326b00b35e00168b83fa068931f11be3984295b7bf",
                rename={"exiftool(-k).exe": "exiftool.exe"},
            ),
            # macOS/Linux: Perl-Distribution, läuft mit /usr/bin/perl
            "macos-arm64": _EXIFTOOL_PERL,
            "linux-x64": _EXIFTOOL_PERL,
        },
    ),
    Tool(  # nur Linux: dem Perl des Systems fehlt es dort meist (in macOS und im Windows-Paket enthalten)
        name="perl-archive-zip",
        version="1.70",
        license="Perl Artistic License oder GPL (wie Perl selbst)",
        downloads={
            "linux-x64": Download(
                url="https://cpan.metacpan.org/authors/id/P/PH/PHRED/Archive-Zip-1.70.tar.gz",
                sha256="8ac866983d05205f83ff44900d6aac9ca627b23d02a3caed519f7911e4f9c858",
                keep=("lib/*", "README*", "LICENSE*"),
            ),
        },
    ),
    Tool(
        name="ffmpeg",
        version="9.1 (BtbN, LGPL, statisch)",
        license="LGPL 3.0 oder später (Build mit --enable-version3, ohne GPL und nonfree)",
        downloads={
            "windows-x64": Download(
                url=f"https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/{FFMPEG_TAG}/{FFMPEG_NAME}.zip",
                sha256="b6542fbb6d391bab3c52f77210e2403b3804b90241c3099f8497d8f4ca772536",
                keep=("bin/ffmpeg.exe", "bin/ffprobe.exe", "LICENSE.txt"),
            ),
            "linux-x64": Download(
                url=f"https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/{FFMPEG_TAG}/"
                    f"{FFMPEG_NAME.replace('win64-lgpl', 'linux64-lgpl-shared')}.tar.xz",
                sha256="aa4a7da5ba80ffa819dd4eed785a40a5b3e28b513d72e48670208ec8f2afbbfc",
                # geteilte Bibliotheken: ffmpeg und ffprobe brauchen zusammen nur halb so viel Platz. Geladen werden sie unter
                # dem kurzen Namen, der im Archiv ein (hier übersprungener) Link ist.
                keep=("bin/ffmpeg", "bin/ffprobe", "LICENSE.txt", *(f"lib/{n}" for n in _FFMPEG_LIBS)),
                rename={f"lib/{n}": "lib/" + ".".join(n.split(".")[:3]) for n in _FFMPEG_LIBS},
            ),
            # macOS: keine fertigen LGPL-Bauten; aus dem Quelltext mit scripts/bauen/macos_ffmpeg.sh.
        },
    ),
    Tool(
        name="siegfried",
        version=SIEGFRIED_VERSION,
        license="Apache License 2.0",
        downloads={
            # "static"-Builds enthalten die PRONOM-Signaturdatei bereits.
            "windows-x64": Download(
                url=f"https://github.com/richardlehane/siegfried/releases/download/v{SIEGFRIED_VERSION}/siegfried_{_SF}_win64_static.zip",
                sha256="9b30d4e6ab9517e2e20f3d0b952e3f816899ecfe264c8bb3a7c9dab56b2d8b75",
                strip_top=False,
            ),
            # Heißt „mac64“, ist aber für Apple-Chips gebaut (arm64); für Intel-Macs gibt es keinen Bau.
            "macos-arm64": _SIEGFRIED_MAC,
            "linux-x64": Download(
                url=f"https://github.com/richardlehane/siegfried/releases/download/v{SIEGFRIED_VERSION}/siegfried_{_SF}_linux64_static.zip",
                sha256="c8cb3ec3c536863bd477cea7cd1b1213843b4bcad7e9d64bcea4d131e2bb9a01",
                strip_top=False,
            ),
        },
    ),
]


def current_platform() -> str:
    machine = platform.machine().lower()
    arch = "arm64" if machine in ("arm64", "aarch64") else "x64"
    if sys.platform == "win32":
        return f"windows-{arch}"
    if sys.platform == "darwin":
        return f"macos-{arch}"
    return f"linux-{arch}"


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url: str, dst: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "remmeta-fetch-tools"})
    with urllib.request.urlopen(req, timeout=60) as resp, dst.open("wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        while chunk := resp.read(1 << 20):
            out.write(chunk)
            done += len(chunk)
            if total:
                print(f"\r  {done * 100 // total:3d} %  ({done >> 20} / {total >> 20} MiB)", end="", flush=True)
    print()


def _safe_target(base: Path, member: str, strip_top: bool) -> Path | None:
    """Zielpfad für einen Archiv-Eintrag; None = überspringen. Verhindert Pfade außerhalb von base."""
    parts = [p for p in PurePosixPath(member.replace("\\", "/")).parts if p not in ("", ".")]
    if strip_top:
        parts = parts[1:]
    if not parts:
        return None
    if any(p == ".." for p in parts) or ":" in parts[0] or parts[0].startswith("/"):
        raise ValueError(f"Unsicherer Pfad im Archiv: {member!r}")
    target = base.joinpath(*parts).resolve()
    if not target.is_relative_to(base.resolve()):
        raise ValueError(f"Unsicherer Pfad im Archiv: {member!r}")
    return target


def _wanted(base: Path, target: Path, keep: tuple[str, ...]) -> bool:
    if not keep:
        return True
    rel = target.relative_to(base.resolve()).as_posix()
    return any(fnmatch.fnmatchcase(rel, pat) for pat in keep)


def extract(archive: Path, dest: Path, strip_top: bool, keep: tuple[str, ...] = ()) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                target = _safe_target(dest, info.filename, strip_top)
                if target is None or info.is_dir() or not _wanted(dest, target, keep):
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, target.open("wb") as out:
                    shutil.copyfileobj(src, out)
                if (info.external_attr >> 16) & 0o111:
                    target.chmod(0o755)
    elif archive.name.endswith((".tar.gz", ".tar.xz")):
        with tarfile.open(archive, "r:*") as tf:
            for member in tf.getmembers():
                target = _safe_target(dest, member.name, strip_top)
                if target is None or not _wanted(dest, target, keep):
                    continue
                if member.isfile():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    src = tf.extractfile(member)
                    assert src is not None
                    with src, target.open("wb") as out:
                        shutil.copyfileobj(src, out)
                    if member.mode & 0o111:
                        target.chmod(0o755)
                # Links und Gerätedateien werden bewusst übersprungen.
    else:
        raise ValueError(f"Unbekanntes Archivformat: {archive.name}")


def install(tool: Tool, plat: str, force: bool = False) -> str:
    dl = tool.downloads.get(plat)
    if dl is None and tool.name == "ffmpeg" and plat == "macos-arm64":
        there = (VENDOR / plat / "ffmpeg" / "bin" / "ffmpeg").is_file()
        return "ffmpeg: schon vorhanden" if there else "ffmpeg: bitte mit scripts/bauen/macos_ffmpeg.sh bauen"
    if dl is None:
        return f"{tool.name}: für {plat} noch nicht festgelegt – übersprungen"
    dest = VENDOR / plat / tool.name
    marker = dest / ".remmeta-tool.json"
    if not force and marker.exists():
        try:
            if json.loads(marker.read_text("utf-8")).get("sha256") == dl.sha256:
                return f"{tool.name} {tool.version}: schon vorhanden"
        except (OSError, ValueError):
            pass

    print(f"{tool.name} {tool.version}: lade {dl.url}")
    with tempfile.TemporaryDirectory(prefix="remmeta-fetch-") as tmp:
        archive = Path(tmp) / (dl.filename or dl.url.rsplit("/", 1)[-1])
        download(dl.url, archive)
        actual = sha256_of(archive)
        if actual != dl.sha256:
            raise RuntimeError(
                f"SHA256 stimmt nicht für {archive.name}:\n  erwartet {dl.sha256}\n  erhalten {actual}"
            )
        staging = Path(tmp) / "staging"
        extract(archive, staging, dl.strip_top, dl.keep)
        for old, new in dl.rename.items():
            (staging / old).rename(staging / new)
        (staging / ".remmeta-tool.json").write_text(
            json.dumps({"name": tool.name, "version": tool.version, "url": dl.url, "sha256": dl.sha256}, indent=2),
            "utf-8",
        )
        if dest.exists():
            shutil.rmtree(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(staging), str(dest))
    return f"{tool.name} {tool.version}: installiert nach {dest.relative_to(ROOT)}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--platform", default=current_platform())
    ap.add_argument("--force", action="store_true", help="auch vorhandene Tools neu laden")
    args = ap.parse_args(argv)
    for tool in TOOLS:
        if tool.name == "perl-archive-zip" and args.platform not in tool.downloads:
            continue
        print(install(tool, args.platform, args.force))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
