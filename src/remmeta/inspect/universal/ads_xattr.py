"""Versteckte Zusatzdaten am Dateisystem: Windows-ADS (z. B. Zone.Identifier) und macOS-xattrs.

Dazu AppleDouble-Dateien (``._name``) neben der Datei oder die Datei selbst, wenn sie eine ist.
"""

from __future__ import annotations

import configparser
import os
import sys
from pathlib import Path

from ..base import Context, FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from .appledouble import describe_xattr, parse_appledouble

GROUP_ADS = "Alternative Datenströme (ADS)"
GROUP_XATTR = "Erweiterte Attribute (xattr)"
GROUP_AD = "AppleDouble (._-Datei)"
MAX_READ = 1024 * 1024


def list_ads(path: Path) -> list[tuple[str, int]]:
    """Alle benannten Datenströme einer Datei (ohne den Hauptstrom) als (Name, Größe)."""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    class WIN32_FIND_STREAM_DATA(ctypes.Structure):
        _fields_ = [("StreamSize", ctypes.c_longlong), ("cStreamName", ctypes.c_wchar * (260 + 36))]

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.FindFirstStreamW.restype = wintypes.HANDLE
    k.FindFirstStreamW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k.FindNextStreamW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    k.FindClose.argtypes = [wintypes.HANDLE]
    data = WIN32_FIND_STREAM_DATA()
    h = k.FindFirstStreamW(str(path), 0, ctypes.byref(data), 0)
    if h in (None, wintypes.HANDLE(-1).value, -1):
        return []
    out = []
    try:
        while True:
            name = data.cStreamName  # ":Name:$DATA"
            if name != "::$DATA":
                out.append((name[1:].rsplit(":$DATA", 1)[0], int(data.StreamSize)))
            if not k.FindNextStreamW(h, ctypes.byref(data)):
                break
    finally:
        k.FindClose(h)
    return out


def fs_extras(path: Path) -> dict[str, int]:
    """Zusatzdaten, die nur im Dateisystem an der Datei hängen, als Name → Größe: Windows-ADS (z. B.
    ``Zone.Identifier``), macOS- und Linux-xattrs (z. B. Finder-Tags). Leer, wenn nichts da ist oder nichts lesbar."""
    try:
        if sys.platform == "win32":
            return dict(list_ads(path))
        if sys.platform == "darwin":
            return {k: len(v) for k, v in _macos_xattrs(path).items()}
        if hasattr(os, "listxattr"):
            return {n: len(os.getxattr(path, n)) for n in os.listxattr(path)}
    except OSError:
        pass
    return {}


def read_ads(path: Path, name: str, limit: int = MAX_READ) -> bytes:
    with open(f"{path}:{name}", "rb") as fh:
        return fh.read(limit)


def _macos_xattrs(path: Path) -> dict[str, bytes]:
    if sys.platform != "darwin":
        return {}
    import ctypes
    import os

    libc = ctypes.CDLL("libc.dylib", use_errno=True)
    p = os.fsencode(str(path))
    size = libc.listxattr(p, None, 0, 1)  # XATTR_NOFOLLOW
    if size <= 0:
        return {}
    buf = ctypes.create_string_buffer(size)
    size = libc.listxattr(p, buf, size, 1)
    out: dict[str, bytes] = {}
    for raw in buf.raw[:max(size, 0)].split(b"\x00"):
        if not raw:
            continue
        n = libc.getxattr(p, raw, None, 0, 0, 1)
        if n < 0:
            continue
        val = ctypes.create_string_buffer(max(n, 1))
        n = libc.getxattr(p, raw, val, min(n, MAX_READ), 0, 1)
        out[raw.decode("utf-8", "replace")] = val.raw[:max(n, 0)]
    return out


def _zone_identifier(raw: bytes) -> dict[str, str]:
    text = raw.decode("utf-8-sig", "replace") if not raw.startswith(b"\xff\xfe") else raw.decode("utf-16")
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        cp.read_string(text)
    except configparser.Error:
        return {}
    return dict(cp["ZoneTransfer"]) if cp.has_section("ZoneTransfer") else {}


_ZONES = {"0": "Lokaler Computer", "1": "Lokales Intranet", "2": "Vertrauenswürdige Sites", "3": "Internet",
          "4": "Eingeschränkte Sites"}


class AdsXattr:
    name = "ADS/xattr"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.is_top or f.kind.kind == "appledouble"

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        if f.is_top:
            self._ads(f.path, r)
            self._xattrs(f.path, r)
            sibling = f.path.with_name("._" + f.path.name)
            if sibling.is_file() and sibling != f.path:
                self._appledouble(sibling.read_bytes()[:16 * MAX_READ], r, f"neben der Datei: {sibling.name}")
        if f.kind.kind == "appledouble":
            self._appledouble(bytes(f.data[:16 * MAX_READ]), r, "diese Datei")
        return r

    def _ads(self, path: Path, r: AnalyzerResult) -> None:
        if sys.platform != "win32":
            return
        streams = list_ads(path)
        if not streams:
            r.add(GROUP_ADS, "Datenströme", "keine")
            return
        for name, size in streams:
            try:
                raw = read_ads(path, name)
            except OSError as e:
                r.add(GROUP_ADS, name, f"{size} Bytes (nicht lesbar: {e})", risk=RISK_INFO)
                continue
            if name == "Zone.Identifier":
                zi = _zone_identifier(raw)
                zone = zi.get("zoneid", "?")
                r.add(GROUP_ADS, "Zone.Identifier", f"Zone {zone} ({_ZONES.get(zone, '?')})", risk=RISK_WARN,
                      note="Windows-Download-Markierung")
                for key, label in (("referrerurl", "Verweisende Seite"), ("hosturl", "Download-Adresse"),
                                   ("lastwriterpackagefamilyname", "Herunterladende App")):
                    if zi.get(key):
                        r.add(GROUP_ADS, label, zi[key], risk=RISK_WARN, key=f"Zone.Identifier:{key}")
                if zi.get("hosturl") or zi.get("referrerurl"):
                    r.warnings.append("Download-Herkunft gespeichert (Zone.Identifier mit Adresse)")
                else:
                    r.warnings.append("Datei ist als Download markiert (Zone.Identifier)")
            else:
                value, note, sensitive = describe_xattr(name, raw)
                r.add(GROUP_ADS, name, f"{size} Bytes: {value[:300]}", note=note,
                      risk=RISK_WARN if sensitive else RISK_INFO)
                r.warnings.append(f"Versteckter Datenstrom „{name}“ ({size} Bytes)")

    def _xattrs(self, path: Path, r: AnalyzerResult) -> None:
        if sys.platform != "darwin":
            return
        attrs = _macos_xattrs(path)
        if not attrs:
            r.add(GROUP_XATTR, "Attribute", "keine")
            return
        self._show_attrs(attrs, r, GROUP_XATTR)

    def _show_attrs(self, attrs: dict[str, bytes], r: AnalyzerResult, group: str) -> None:
        for name, raw in attrs.items():
            value, note, sensitive = describe_xattr(name, raw)
            r.add(group, name, value, note=note, risk=RISK_WARN if sensitive else RISK_INFO)
            if name == "com.apple.metadata:kMDItemWhereFroms":
                r.warnings.append("Download-Adresse gespeichert (kMDItemWhereFroms)")
            elif name == "com.apple.quarantine":
                r.warnings.append("Datei ist als Download markiert (com.apple.quarantine)")

    def _appledouble(self, data: bytes, r: AnalyzerResult, where: str) -> None:
        try:
            info = parse_appledouble(data)
        except ValueError as e:
            r.add(GROUP_AD, "Fehler", str(e))
            return
        r.add(GROUP_AD, "Quelle", where)
        r.add(GROUP_AD, "Einträge", ", ".join(f"{n} ({ln} B)" for _, n, _, ln in info["entries"]))
        if info["resource_fork"]:
            r.add(GROUP_AD, "Resource-Fork", f"{info['resource_fork']} Bytes", risk=RISK_INFO)
        self._show_attrs(info["xattrs"], r, GROUP_AD)
        r.warnings.append("AppleDouble-Daten vom Mac vorhanden (enthalten erweiterte Attribute)")
