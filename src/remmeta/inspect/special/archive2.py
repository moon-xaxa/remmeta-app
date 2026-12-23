"""Archive Teil 2 (V6b): 7z, RAR, CAB, ISO.

- 7z (py7zr): Inhaltsliste mit Änderungs-, Erstell- und Zugriffszeiten (UTC), Windows-Attribute bzw. Unix-Rechte
  (verraten das Betriebssystem), Kompression, Verschlüsselung; Inhalt wird mit py7zr entpackt
- RAR (rarfile): Format (RAR 4/5), Kommentar, Besitzer-Namen (RAR 5 unter Linux/macOS), Betriebssystem, Zeiten,
  Original-Archivname und -zeit (RAR 7, selbst gelesen), Verknüpfungsziele; Inhalt über bsdtar
- CAB (Kopf selbst gelesen, [MS-CAB]): Set-ID, Folge-Archive mit Datenträgernamen, Kompression, Signatur, Zeiten
  (Ortszeit); Inhalt über bsdtar
- ISO (pycdlib): Datenträger-Angaben (System, Herausgeber, Ersteller, Programm, Zeiten mit Zeitzone), Joliet,
  Rock Ridge (UID/GID), UDF, El Torito; Inhalt mit pycdlib

bsdtar ist auf Windows 10/11 (``System32\\tar.exe``) und macOS (``/usr/bin/tar``) eingebaut; so muss weder 7-Zip
noch unRAR mitgeliefert werden.
"""

from __future__ import annotations

import datetime as dt
import functools
import os
import shutil
import struct
import subprocess
from collections import Counter
from pathlib import Path

from .. import fmt
from ..base import Context, FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult, EmbeddedItem
from ..sensitive import CAT_LINK_ID, CAT_PATH, CAT_PERSON, CAT_SOFTWARE, CAT_TEXT, CAT_TIME
from .archive import _GENERIC_USERS, _UID_NOTE, MAX_LIST, _filetime, _mode, _t, _tz_text, _utc
from .docutil import cert_names

G_7Z, G_7Z_LIST = "7z-Archiv", "7z-Inhalt"
G_RAR, G_RAR_LIST = "RAR-Archiv", "RAR-Inhalt"
G_CAB, G_CAB_LIST = "CAB-Archiv", "CAB-Inhalt"
G_ISO, G_ISO_LIST = "ISO-Abbild", "ISO-Inhalt"
ORIGIN_7Z, ORIGIN_RAR, ORIGIN_CAB, ORIGIN_ISO = "7z-Eintrag", "RAR-Eintrag", "CAB-Eintrag", "ISO-Eintrag"
MAX_TOOL_ENTRIES = 1000  # mehr Einträge entpackt bsdtar nicht (es entpackt immer alles)

_WIN_ATTRS = ((0x01, "schreibgeschützt"), (0x02, "versteckt"), (0x04, "System"))


# --- gemeinsam: Auswahl und Entpacken -------------------------------------------------------------------------------

def _plan(f: FileInput, ctx: Context, r: AnalyzerResult, group: str, entries: list[tuple[str, int]], origin: str,
          tool: bool = False) -> list[tuple[str, int]] | None:
    """Welche Dateien (Name, Größe laut Kopf) entpackt werden. None = nicht entpacken, nur als Liste weitergeben."""
    lim = ctx.options.limits
    if not (ctx.options.recurse and f.depth < lim.max_depth):
        for name, size in entries[:lim.max_children]:
            r.children.append(EmbeddedItem(name, origin, size))
        return None
    if len(entries) > lim.max_children:
        r.warnings.append(f"Nur die ersten {lim.max_children} Einträge analysiert")
    chosen, budget = [], lim.max_total_extracted - ctx.extracted_total
    for name, size in entries[:lim.max_children]:
        if size > lim.max_child_size or size > budget:
            r.add(group, "Nicht entpackt (Limit)", f"{name} ({fmt.size(size)})")
            continue
        budget -= size
        chosen.append((name, size))
    if tool:  # bsdtar entpackt alles: Summe aller Einträge muss passen
        total = sum(s for _, s in entries)
        if len(entries) > MAX_TOOL_ENTRIES or total > lim.max_total_extracted - ctx.extracted_total:
            r.add(group, "Nicht entpackt (Limit)", f"{len(entries)} Einträge, {fmt.size(total)} – zu viel für den "
                  "Inhalt-Check; nur die Liste wird angezeigt")
            return None
    return chosen


def _attach(ctx: Context, r: AnalyzerResult, base: Path, chosen: list[tuple[str, int]], origin: str) -> None:
    for name, _ in chosen:
        p = base / name.replace("\\", "/").lstrip("/")
        try:
            if not p.is_file() or not p.resolve().is_relative_to(base.resolve()):
                continue
            size = p.stat().st_size
        except OSError:
            continue
        ctx.extracted_total += size
        r.children.append(EmbeddedItem(name, origin, size, path=p))


@functools.lru_cache(maxsize=1)
def bsdtar() -> str | None:
    """Pfad zum eingebauten bsdtar (libarchive) oder None."""
    if os.name == "nt":
        cands = [Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "tar.exe"]
    else:
        cands = [Path("/usr/bin/bsdtar"), Path("/usr/bin/tar"), Path(shutil.which("bsdtar") or "/nonexistent")]
    from ...core.tools import popen_kwargs

    for c in cands:
        if not c.is_file():
            continue
        try:
            out = subprocess.run([str(c), "--version"], capture_output=True, timeout=10, **popen_kwargs()).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        if b"bsdtar" in out or b"libarchive" in out:
            return str(c)
    return None


def _tool_extract(f: FileInput, ctx: Context, r: AnalyzerResult, group: str, chosen: list[tuple[str, int]],
                  origin: str) -> None:
    """Archiv mit bsdtar in einen Temp-Ordner entpacken (Archiv über stdin, damit Sonderzeichen im Pfad egal sind)."""
    tar = bsdtar()
    if not tar:
        r.add(group, "Inhalt", "nicht entpackt – bsdtar fehlt (eingebaut ab Windows 10 bzw. in macOS)")
        return
    from ...core.tools import popen_kwargs

    base = ctx.new_temp_path("inhalt")
    base.mkdir(exist_ok=True)
    try:
        with open(f.path, "rb") as fh:
            res = subprocess.run([tar, "-x", "-f", "-"], stdin=fh, cwd=base, capture_output=True, timeout=600,
                                 **popen_kwargs())
    except (OSError, subprocess.SubprocessError) as e:
        r.add(group, "Inhalt", f"nicht entpackbar: {e}")
        return
    if res.returncode:
        msg = res.stderr.decode("utf-8", "replace").strip().splitlines()
        r.add(group, "Entpacken", f"bsdtar meldet: {msg[0][:200] if msg else res.returncode}",
              note="Einträge, die sich entpacken ließen, werden trotzdem analysiert")
    _attach(ctx, r, base, chosen, origin)


def _range(r: AnalyzerResult, group: str, label: str, times: list[dt.datetime], suffix: str, note: str) -> None:
    if times:
        lo, hi = min(times), max(times)
        r.add(group, label, f"{_t(lo)} bis {_t(hi)}{suffix}" if _t(lo) != _t(hi) else f"{_t(lo)}{suffix}",
              risk=RISK_INFO, cat=CAT_TIME, note=note)


def _owners(r: AnalyzerResult, group: str, users: Counter, groups: Counter) -> None:
    """Benutzer- und Gruppennamen (wie bei TAR): persönliche Namen gelb."""
    for (name, uid), n in users.most_common(5):
        personal = bool(name) and name not in _GENERIC_USERS
        r.add(group, "Benutzer", f"{name or '(kein Name)'}" + (f" (UID {uid})" if uid is not None else "")
              + (f", {n}×" if len(users) > 1 else ""), risk=RISK_WARN if personal else RISK_INFO,
              cat=CAT_PERSON if personal else CAT_LINK_ID,
              note="Name des Benutzerkontos, dem die Dateien beim Packen gehörten"
              + (f"; {_UID_NOTE[uid]}" if uid in _UID_NOTE else ""))
    for (name, gid), n in groups.most_common(3):
        r.add(group, "Gruppe", f"{name or '(kein Name)'}" + (f" (GID {gid})" if gid is not None else "")
              + (f", {n}×" if len(groups) > 1 else ""), risk=RISK_INFO if name and name not in _GENERIC_USERS else "",
              cat=CAT_PERSON if name and name not in _GENERIC_USERS else "",
              note="„staff“ ist die Standardgruppe auf dem Mac" if name == "staff" else "")


def _win_attrs(attrs: list[int]) -> str:
    c = Counter(label for a in attrs for bit, label in _WIN_ATTRS if a & bit)
    return ", ".join(f"{n}× {label}" for label, n in c.items())


# --- 7z -------------------------------------------------------------------------------------------------------------

class SevenZipDetails:
    """7z: Inhaltsliste mit Zeiten, Attributen und Rechten, Kompression, Verschlüsselung; Dateien als Kinder."""

    name = "7z-Archiv"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "7z"

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        import py7zr

        r = AnalyzerResult()
        b = f.data
        if len(b) >= 8:
            r.add(G_7Z, "Format", f"7z, Version {b[6]}.{b[7]}")
        try:
            z = py7zr.SevenZipFile(f.path)
        except py7zr.PasswordRequired:
            r.add(G_7Z, "Verschlüsselt", "auch die Dateinamen (Kopf mit Passwort geschützt)",
                  note="ohne Passwort sind nur Größe und Format sichtbar")
            return r
        except Exception as e:  # noqa: BLE001 – py7zr wirft bei kaputten Dateien sehr verschiedene Fehler
            r.add(G_7Z, "Hinweis", f"nicht lesbar: {e}")
            return r
        with z:
            props = [fi.file_properties() for fi in z.files]
            try:
                info = z.archiveinfo()
            except Exception:  # noqa: BLE001 – py7zr wirft sehr Verschiedenes
                info = None
                r.unread(G_7Z, ["Packverfahren"])
            encrypted = z.needs_password()
            self._summary(props, info, encrypted, r)
            entries = [(p["filename"], int(p.get("uncompressed") or 0)) for p in props
                       if not p.get("is_directory") and not p.get("emptystream")]
            chosen = _plan(f, ctx, r, G_7Z, entries, ORIGIN_7Z)
            if chosen and not encrypted:
                base = ctx.new_temp_path("inhalt")
                base.mkdir(exist_ok=True)
                try:
                    z.reset()
                    z.extract(path=base, targets=[n for n, _ in chosen])
                except Exception as e:  # noqa: BLE001
                    r.add(G_7Z, "Entpacken", f"nicht vollständig möglich: {e}")
                _attach(ctx, r, base, chosen, ORIGIN_7Z)
            elif chosen:
                r.add(G_7Z, "Inhalt", "nicht entpackt (Passwort nötig)")
        return r

    @staticmethod
    def _summary(props: list[dict], info, encrypted: bool, r: AnalyzerResult) -> None:
        files = [p for p in props if not p.get("is_directory")]
        r.add(G_7Z, "Einträge", f"{len(files)} Dateien, {len(props) - len(files)} Ordner")
        total = sum(int(p.get("uncompressed") or 0) for p in files)
        if info:
            ratio = f" (Verhältnis {total / info.stat.st_size:.1f} : 1)" if info.stat.st_size else ""
            r.add(G_7Z, "Größe entpackt", fmt.size(total) + ratio)
            methods = ", ".join(info.method_names)
            r.add(G_7Z, "Kompression", methods + (f", fest (solid, {info.blocks} Blöcke)" if info.solid else ""))
        if encrypted:
            r.add(G_7Z, "Verschlüsselt", "Inhalt mit Passwort (AES-256)", note="Namen, Größen und Zeiten sind lesbar")

        def times(key: str) -> list[dt.datetime]:
            out = []
            for p in props:
                ts = p.get(key)
                if ts is not None:
                    try:
                        d = _utc(ts.totimestamp())
                    except (AttributeError, ValueError, OverflowError):
                        d = None
                    if d:
                        out.append(d)
            return out

        mt, ct, at = times("lastwritetime"), times("creationtime"), times("lastaccesstime")
        _range(r, G_7Z, "Zeitraum der Einträge", mt, " UTC", "Änderungszeiten der Dateien beim Packen")
        if ct:
            r.add(G_7Z, "Erstellt (frühester)", f"{_t(min(ct))} UTC", risk=RISK_INFO, cat=CAT_TIME,
                  note="Erstellzeit der Originaldateien (nur wenn das Packprogramm sie speichert)")
        if at:
            r.add(G_7Z, "Letzter Zugriff (spätester)", f"{_t(max(at))} UTC", risk=RISK_INFO, cat=CAT_TIME)
        attrs = [int(p.get("attributes") or 0) for p in props if "attributes" in p]
        unix = [a >> 16 for a in attrs if a & 0x8000]
        if unix and {m & 0o777 for m in unix} <= {0o666, 0o777}:
            r.add(G_7Z, "Gepackt unter", "vermutlich Windows mit tar.exe (libarchive)", risk=RISK_INFO,
                  cat=CAT_SOFTWARE, note="libarchive unter Windows trägt immer die Unix-Rechte 666/777 ein")
            r.add(G_7Z, "Unix-Rechte", ", ".join(f"{m} ({n}×)" for m, n in
                                                 Counter(oct(m & 0o777)[2:] for m in unix).most_common(6)))
        elif unix:
            r.add(G_7Z, "Gepackt unter", "Linux/macOS (Unix-Rechte gespeichert)", risk=RISK_INFO, cat=CAT_SOFTWARE,
                  note="7-Zip für Linux/macOS (7zz, p7zip), Keka, libarchive oder py7zr speichern Unix-Rechte; "
                       "7-Zip unter Windows nicht")
            modes = Counter(oct(m & 0o777)[2:] for m in unix)
            r.add(G_7Z, "Unix-Rechte", ", ".join(f"{m} ({n}×)" for m, n in modes.most_common(6)))
        elif attrs:
            r.add(G_7Z, "Gepackt unter", "Windows (nur Windows-Attribute)", risk=RISK_INFO, cat=CAT_SOFTWARE,
                  note="typisch für 7-Zip, NanaZip oder WinRAR unter Windows")
        special = _win_attrs(attrs)
        if special:
            r.add(G_7Z, "Windows-Attribute", special)

        for p in props[:MAX_LIST]:
            parts = ["Ordner" if p.get("is_directory") else fmt.size(int(p.get("uncompressed") or 0))]
            for key, label in (("lastwritetime", "geändert"), ("creationtime", "erstellt"),
                               ("lastaccesstime", "Zugriff")):
                ts = p.get(key)
                d = _utc(ts.totimestamp()) if ts is not None and hasattr(ts, "totimestamp") else None
                if d:
                    parts.append(f"{label} {_t(d)} UTC")
            a = int(p.get("attributes") or 0)
            if a & 0x8000:
                parts.append(_mode(a >> 16, bool(p.get("is_directory"))))
            labels = [label for bit, label in _WIN_ATTRS if a & bit]
            if labels:
                parts.append(", ".join(labels))
            r.add(G_7Z_LIST, p["filename"], ", ".join(parts))
        if len(props) > MAX_LIST:
            r.add(G_7Z_LIST, "…", f"weitere {len(props) - MAX_LIST} Einträge nicht gelistet")


# --- RAR ------------------------------------------------------------------------------------------------------------

_RAR_OS = {0: "MS-DOS", 1: "OS/2", 2: "Windows", 3: "Unix (Linux/macOS)", 4: "Mac OS (klassisch)", 5: "BeOS"}
RAR5_SIG = b"Rar!\x1a\x07\x01\x00"


def _vint(b, pos: int) -> tuple[int, int]:
    n = shift = 0
    while pos < len(b) and shift < 70:
        c = b[pos]
        n |= (c & 0x7F) << shift
        pos += 1
        if not c & 0x80:
            return n, pos
        shift += 7
    raise ValueError("vint abgeschnitten")


def rar5_main_meta(b) -> dict:
    """RAR-7-Archiv-Metadaten aus dem Hauptkopf (Original-Archivname und -zeit; rarfile liest sie nicht)."""
    if bytes(b[:8]) != RAR5_SIG:
        return {}
    try:
        size, p = _vint(b, 12)
        end = p + size
        htype, p = _vint(b, p)
        if htype != 1:  # 4 = verschlüsselter Kopf
            return {}
        hflags, p = _vint(b, p)
        extra = 0
        if hflags & 1:
            extra, p = _vint(b, p)
        if hflags & 2:
            _, p = _vint(b, p)
        q = end - extra
        out: dict = {}
        while q < end:
            rsize, q2 = _vint(b, q)
            rtype, q3 = _vint(b, q2)
            if rtype == 2:
                flags, s = _vint(b, q3)
                if flags & 1:
                    n, s = _vint(b, s)
                    out["name"] = bytes(b[s:s + n]).decode("utf-8", "replace")
                    s += n
                if flags & 2:
                    if flags & 4:
                        if flags & 8:
                            out["time"] = _utc(struct.unpack_from("<Q", b, s)[0] / 1e9)
                        else:
                            out["time"] = _utc(struct.unpack_from("<I", b, s)[0])
                    else:
                        out["time"] = _filetime(struct.unpack_from("<Q", b, s)[0])
            q = q2 + rsize
        return out
    except (ValueError, IndexError, struct.error):
        return {}


class RarDetails:
    """RAR 4/5: Format, Kommentar, Besitzer, Betriebssystem, Zeiten, Original-Archivname; Inhalt über bsdtar."""

    name = "RAR-Archiv"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "rar"

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        import rarfile

        r = AnalyzerResult()
        rar5 = bytes(f.data[:8]) == RAR5_SIG
        try:
            rf = rarfile.RarFile(f.path)
        except rarfile.PasswordRequired:
            return self._header_encrypted(rar5, r)
        except rarfile.NeedFirstVolume as e:
            r.add(G_RAR, "Format", "RAR 5" if rar5 else "RAR 1.5–4")
            r.add(G_RAR, "Hinweis", "Folgeteil eines mehrteiligen Archivs"
                  + (f" (Teil {e.current_volume + 1})" if getattr(e, "current_volume", None) is not None else ""),
                  note="Inhaltsliste und Kopfdaten stehen im ersten Teil (.part1.rar bzw. .rar)")
            return r
        except Exception as e:  # noqa: BLE001
            r.add(G_RAR, "Hinweis", f"nicht lesbar: {e}")
            return r
        with rf:
            infos = rf.infolist()
            if not infos and rf.needs_password():  # RAR 5 mit -hp: rarfile öffnet, sieht aber keine Einträge
                return self._header_encrypted(rar5, r)
            if not infos:
                r.add(G_RAR, "Hinweis", "keine Einträge lesbar (leer, abgeschnitten oder beschädigt)")
            self._summary(f, rf, infos, rar5, r)
            entries = [(i.filename, i.file_size or 0) for i in infos if not i.is_dir() and not i.file_redir]
            chosen = _plan(f, ctx, r, G_RAR, entries, ORIGIN_RAR, tool=True)
            if chosen:
                if rf.needs_password():
                    r.add(G_RAR, "Inhalt", "nicht entpackt (Passwort nötig)")
                else:
                    _tool_extract(f, ctx, r, G_RAR, chosen, ORIGIN_RAR)
        return r

    @staticmethod
    def _header_encrypted(rar5: bool, r: AnalyzerResult) -> AnalyzerResult:
        r.add(G_RAR, "Format", "RAR 5" if rar5 else "RAR 1.5–4")
        r.add(G_RAR, "Verschlüsselt", "auch die Dateinamen (Kopf mit Passwort geschützt)",
              note="ohne Passwort sind nur Größe und Format sichtbar")
        return r

    @staticmethod
    def _summary(f: FileInput, rf, infos: list, rar5: bool, r: AnalyzerResult) -> None:
        import rarfile

        main = getattr(getattr(rf, "_file_parser", None), "_main", None)
        mflags = getattr(main, "flags", 0) or 0
        need = Counter(i.extract_version for i in infos if getattr(i, "extract_version", None))
        fmt_text = "RAR 5 (WinRAR 5 und neuer)" if rar5 else "RAR 1.5–4 (altes Format, WinRAR bis 4.x)"
        if not rar5 and need:
            v = need.most_common(1)[0][0]
            fmt_text += f", zum Entpacken nötig: Version {v // 10}.{v % 10}"
        r.add(G_RAR, "Format", fmt_text)
        files = [i for i in infos if not i.is_dir()]
        r.add(G_RAR, "Einträge", f"{len(files)} Dateien, {len(infos) - len(files)} Ordner")
        total = sum(i.file_size or 0 for i in files)
        r.add(G_RAR, "Größe entpackt", fmt.size(total) + (f" (Verhältnis {total / f.size:.1f} : 1)" if f.size else ""))
        props = [label for flag, label in ((rarfile.RAR_MAIN_SOLID, "fest (solid)"),
                                           (rarfile.RAR_MAIN_VOLUME, "mehrteilig"),
                                           (rarfile.RAR_MAIN_RECOVERY, "mit Wiederherstellungsdaten"),
                                           (rarfile.RAR_MAIN_LOCK, "gesperrt (nicht mehr änderbar)"))
                 if mflags & flag]
        if props:
            r.add(G_RAR, "Eigenschaften", ", ".join(props),
                  note="mehrteilig: Dateien, die in den nächsten Teil reichen, sind aus diesem Teil allein nicht "
                       "entpackbar" if mflags & rarfile.RAR_MAIN_VOLUME else "")
        if rf.comment:
            r.add(G_RAR, "Archiv-Kommentar", str(rf.comment)[:2000], risk=RISK_WARN, cat=CAT_TEXT)
        for i in infos:
            if getattr(i, "comment", None):
                r.add(G_RAR, f"Kommentar zu {i.filename}", str(i.comment)[:500], risk=RISK_WARN, cat=CAT_TEXT)
        meta = rar5_main_meta(f.data)
        if meta.get("name"):
            r.add(G_RAR, "Ursprünglicher Archivname", meta["name"], risk=RISK_INFO, cat=CAT_PATH,
                  note="von WinRAR 7 gespeichert („Archivname und -zeit speichern“)")
        if meta.get("time"):
            r.add(G_RAR, "Archiv erstellt", f"{_t(meta['time'])} UTC", risk=RISK_INFO, cat=CAT_TIME,
                  note="von WinRAR 7 gespeichert")
        if rf.needs_password():
            r.add(G_RAR, "Verschlüsselt", "Inhalt mit Passwort", note="Namen, Größen und Zeiten sind lesbar")

        systems = Counter(_RAR_OS.get(i.host_os, f"Nr. {i.host_os}") for i in infos)
        if systems:
            r.add(G_RAR, "Gepackt unter", ", ".join(f"{s} ({n}×)" if len(systems) > 1 else s for s, n in
                                                     systems.items()), risk=RISK_INFO, cat=CAT_SOFTWARE,
                  note="Betriebssystem laut Dateikopf")
        packer = ("WinRAR" if "Windows" in systems else "RAR für Linux/macOS („rar“ auf der Kommandozeile)"
                  if any("Unix" in s for s in systems) else "")
        if packer:
            r.add(G_RAR, "Packprogramm (Vermutung)", packer + (" 5 oder neuer" if rar5 and packer == "WinRAR" else ""),
                  risk=RISK_INFO, cat=CAT_SOFTWARE, note="RAR-Archive kann nur RAR/WinRAR selbst erzeugen")
        users = Counter()
        groups = Counter()
        for i in infos:
            own = getattr(i, "file_owner", None)
            if own:
                un, gn, uid, gid = own
                users[(un.decode("utf-8", "replace") if isinstance(un, bytes) else un or "", uid)] += 1
                groups[(gn.decode("utf-8", "replace") if isinstance(gn, bytes) else gn or "", gid)] += 1
        _owners(r, G_RAR, users, groups)

        def aware(d):
            return d if d is None or d.tzinfo else None

        local = any(i.mtime and not i.mtime.tzinfo for i in infos)
        mt = [i.mtime.replace(tzinfo=None) for i in infos if getattr(i, "mtime", None)]
        _range(r, G_RAR, "Zeitraum der Einträge", mt, " (Ortszeit des Packrechners)" if local else " UTC",
               "Änderungszeiten der Dateien beim Packen")
        ct = [aware(i.ctime).replace(tzinfo=None) for i in infos if aware(getattr(i, "ctime", None))]
        at = [aware(i.atime).replace(tzinfo=None) for i in infos if aware(getattr(i, "atime", None))]
        if ct:
            r.add(G_RAR, "Erstellt (frühester)", f"{_t(min(ct))} UTC", risk=RISK_INFO, cat=CAT_TIME,
                  note="Erstellzeit der Originaldateien (WinRAR: „Erstellzeit speichern“)")
        if at:
            r.add(G_RAR, "Letzter Zugriff (spätester)", f"{_t(max(at))} UTC", risk=RISK_INFO, cat=CAT_TIME)
        win = [i.mode for i in infos if i.host_os in (0, 2) and i.mode is not None]
        if _win_attrs(win):
            r.add(G_RAR, "Windows-Attribute", _win_attrs(win))
        links = [(i.filename, i.file_redir[2]) for i in infos if i.file_redir]
        for name, target in links[:20]:
            r.add(G_RAR, f"Verknüpfung {name}", f"→ {target}", risk=RISK_INFO, cat=CAT_PATH,
                  note="Ziel einer Verknüpfung; absolute Pfade verraten Ordner des Packrechners")

        for i in infos[:MAX_LIST]:
            parts = ["Ordner" if i.is_dir() else fmt.size(i.file_size or 0)]
            if i.mtime:
                parts.append(f"geändert {_t(i.mtime.replace(tzinfo=None))}" + (" UTC" if i.mtime.tzinfo else ""))
            for attr, label in (("ctime", "erstellt"), ("atime", "Zugriff")):
                d = aware(getattr(i, attr, None))
                if d:
                    parts.append(f"{label} {_t(d.replace(tzinfo=None))} UTC")
            if i.host_os == 3 and i.mode:
                parts.append(_mode(i.mode, i.is_dir()))
            own = getattr(i, "file_owner", None)
            if own and (own[0] or own[2] is not None):
                un = own[0].decode("utf-8", "replace") if isinstance(own[0], bytes) else own[0]
                gn = own[1].decode("utf-8", "replace") if isinstance(own[1], bytes) else own[1]
                parts.append(f"{un or own[2]}:{gn or own[3]}")
            if i.file_redir:
                parts.append(f"→ {i.file_redir[2]}")
            if i.needs_password():
                parts.append("verschlüsselt")
            r.add(G_RAR_LIST, i.filename, ", ".join(parts))
        if len(infos) > MAX_LIST:
            r.add(G_RAR_LIST, "…", f"weitere {len(infos) - MAX_LIST} Einträge nicht gelistet")


# --- CAB ------------------------------------------------------------------------------------------------------------

_CAB_METHODS = {0: "keine", 1: "MSZIP (Deflate)", 2: "Quantum", 3: "LZX"}


def _cstr(b, p: int, limit: int = 256) -> tuple[str, int]:
    e = b.find(b"\x00", p, min(len(b), p + limit))
    if e < 0:
        raise ValueError("Text ohne Ende")
    return bytes(b[p:e]).decode("latin-1"), e + 1


def _dos_time(date: int, time: int) -> dt.datetime | None:
    try:
        return dt.datetime(1980 + (date >> 9), (date >> 5) & 15, date & 31, time >> 11, (time >> 5) & 63,
                           (time & 31) * 2)
    except ValueError:
        return None


def parse_cab(b) -> dict:
    """Kopf, Ordner und Dateieinträge einer CAB-Datei nach [MS-CAB]."""
    if bytes(b[:4]) != b"MSCF" or len(b) < 36:
        raise ValueError("kein CAB")
    (cb_cab, coff_files, vminor, vmajor, n_folders, n_files, flags, set_id,
     i_cab) = struct.unpack_from("<8xI4xI4xBBHHHHH", b, 0)
    out: dict = {"size": cb_cab, "version": f"{vmajor}.{vminor}", "flags": flags, "set_id": set_id, "index": i_cab}
    p = 36
    res_head = res_folder = 0
    if flags & 4:
        res_head, res_folder, _ = struct.unpack_from("<HBB", b, p)
        p += 4 + res_head
        out["reserve"] = res_head
    for bit, key in ((1, "prev"), (2, "next")):
        if flags & bit:
            cab, p = _cstr(b, p)
            disk, p = _cstr(b, p)
            out[key] = (cab, disk)
    folders = []
    for _ in range(n_folders):
        _, _, comp = struct.unpack_from("<IHH", b, p)
        folders.append(comp)
        p += 8 + res_folder
    out["folders"] = folders
    files = []
    p = coff_files
    for _ in range(n_files):
        size, _, ifolder, date, time, attrs = struct.unpack_from("<IIHHHH", b, p)
        e = b.find(b"\x00", p + 16, min(len(b), p + 16 + 1024))
        if e < 0:
            break
        raw = bytes(b[p + 16:e])
        name = raw.decode("utf-8" if attrs & 0x80 else "cp437", "replace")
        files.append({"name": name.replace("\\", "/"), "size": size, "folder": ifolder,
                      "time": _dos_time(date, time), "attrs": attrs, "utf8": bool(attrs & 0x80)})
        p = e + 1
    out["files"] = files
    return out


class CabDetails:
    """Windows-Cabinet: Kopf, Serie, Kompression, Signatur, Inhaltsliste; Inhalt über bsdtar."""

    name = "CAB-Archiv"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "cab"

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        b = f.data
        try:
            cab = parse_cab(b)
        except ValueError as e:
            r.add(G_CAB, "Hinweis", f"nicht lesbar: {e}")
            return r
        except struct.error:
            r.add(G_CAB, "Hinweis", "nicht lesbar: Kopf abgeschnitten oder beschädigt")
            return r
        files = cab["files"]
        r.add(G_CAB, "Format", f"Microsoft Cabinet, Version {cab['version']}")
        r.add(G_CAB, "Einträge", f"{len(files)} Dateien in {len(cab['folders'])} Ordnern (Kompressionsblöcken)")
        total = sum(x["size"] for x in files)
        r.add(G_CAB, "Größe entpackt", fmt.size(total) + (f" (Verhältnis {total / f.size:.1f} : 1)" if f.size else ""))
        methods = Counter(_CAB_METHODS.get(c & 0xF, f"Nr. {c & 0xF}") + (f" (Fenster 2^{(c >> 8) & 0x1F})"
                                                                        if c & 0xF == 3 else "")
                          for c in cab["folders"])
        if methods:
            r.add(G_CAB, "Kompression", ", ".join(f"{m} ({n}×)" if len(methods) > 1 else m for m, n in methods.items()))
        r.add(G_CAB, "Set-ID", str(cab["set_id"]), note="vom Packprogramm gewählte Nummer, gleich für alle Teile "
              "einer Serie; verbindet Dateien miteinander", cat=CAT_LINK_ID, risk=RISK_INFO if cab["set_id"] else "")
        if cab.get("prev") or cab.get("next") or cab["index"]:
            r.add(G_CAB, "Teil einer Serie", f"Nr. {cab['index'] + 1}")
        for key, label in (("prev", "Vorheriges Archiv"), ("next", "Nächstes Archiv")):
            if cab.get(key):
                name, disk = cab[key]
                r.add(G_CAB, label, f"{name}" + (f" (Datenträger „{disk}“)" if disk else ""), risk=RISK_INFO,
                      cat=CAT_TEXT, note="Name der Folge-Datei und Bezeichnung des Datenträgers, vom Packenden gewählt")
        if cab.get("reserve"):
            r.add(G_CAB, "Reservierter Bereich", f"{cab['reserve']} Bytes",
                  note="Platz für Zusatzdaten, meist für eine digitale Signatur")
        sig = bytes(b[cab["size"]:min(f.size, cab["size"] + (1 << 20))]) if f.size > cab["size"] else b""
        if sig[:1] == b"\x30":
            names = cert_names(sig, 24)
            r.add(G_CAB, "Digitale Signatur", "; ".join(names) if names else "vorhanden", risk=RISK_INFO,
                  cat=CAT_PERSON if names else "", note="Namen aus den Zertifikaten (Aussteller und Herausgeber)")
            if any("Microsoft" in n for n in names):
                r.add(G_CAB, "Packprogramm (Vermutung)", "Microsoft (signiertes Paket, z. B. Update oder Treiber)",
                      risk=RISK_INFO, cat=CAT_SOFTWARE)
        elif f.size > cab["size"] and any(sig[:4096]):
            r.add(G_CAB, "Daten nach dem Ende", f"{fmt.size(f.size - cab['size'])} ab 0x{cab['size']:X}")
        times = [x["time"] for x in files if x["time"]]
        _range(r, G_CAB, "Zeitraum der Einträge", times, " (Ortszeit des Packrechners)",
               "Änderungszeiten der Dateien beim Packen; CAB speichert keine Zeitzone")
        if any(x["utf8"] for x in files):
            r.add(G_CAB, "Kodierung der Namen", "UTF-8 (gekennzeichnet)" if all(x["utf8"] or x["name"].isascii()
                                                                                for x in files) else "gemischt")
        elif not all(x["name"].isascii() for x in files):
            r.add(G_CAB, "Kodierung der Namen", "DOS-Codepage – verrät die Spracheinstellung")
        special = _win_attrs([x["attrs"] for x in files])
        if special:
            r.add(G_CAB, "Windows-Attribute", special)
        if any(x["attrs"] & 0x40 for x in files):
            r.add(G_CAB, "Ausführen nach dem Entpacken", ", ".join(x["name"] for x in files if x["attrs"] & 0x40)[:500],
                  note="Kennzeichen „_A_EXEC“")

        for x in files[:MAX_LIST]:
            parts = [fmt.size(x["size"])]
            if x["time"]:
                parts.append(f"geändert {_t(x['time'])}")
            labels = [label for bit, label in _WIN_ATTRS if x["attrs"] & bit]
            if labels:
                parts.append(", ".join(labels))
            if x["folder"] >= 0xFFFD:
                parts.append({0xFFFD: "Block beginnt im vorherigen Teil", 0xFFFE: "Block reicht in den nächsten Teil",
                              0xFFFF: "Block über mehrere Teile verteilt"}[x["folder"]])
            r.add(G_CAB_LIST, x["name"], ", ".join(parts))
        if len(files) > MAX_LIST:
            r.add(G_CAB_LIST, "…", f"weitere {len(files) - MAX_LIST} Einträge nicht gelistet")

        entries = [(x["name"], x["size"]) for x in files if x["folder"] < 0xFFFD]
        chosen = _plan(f, ctx, r, G_CAB, entries, ORIGIN_CAB, tool=True)
        if chosen:
            if cab.get("prev") or cab.get("next"):
                r.add(G_CAB, "Inhalt", "nicht entpackt (Teil einer Serie; bsdtar kann nur einzelne CAB-Dateien)")
            else:
                _tool_extract(f, ctx, r, G_CAB, chosen, ORIGIN_CAB)
        return r


# --- ISO ------------------------------------------------------------------------------------------------------------

def _iso_text(v) -> str:
    raw = getattr(v, "text", v)
    if isinstance(raw, bytes):
        raw = raw.decode("latin-1", "replace")
    return str(raw or "").strip()


def _vd_date(d) -> tuple[dt.datetime | None, int | None]:
    """Datum aus dem Datenträgerkopf (Ortszeit) und Versatz in Minuten."""
    try:
        if not d or not d.year:
            return None, None
        return dt.datetime(d.year, d.month, d.dayofmonth, d.hour, d.minute, d.second), d.gmtoffset * 15
    except (ValueError, TypeError, AttributeError):
        return None, None


def _dr_date(d) -> tuple[dt.datetime | None, int | None]:
    try:
        if not d or not d.month:
            return None, None
        return (dt.datetime(1900 + d.years_since_1900, d.month, d.day_of_month, d.hour, d.minute, d.second),
                d.gmtoffset * 15)
    except (ValueError, TypeError, AttributeError):
        return None, None


def _dt_text(d: dt.datetime, off: int | None) -> str:
    return f"{_t(d)} ({_tz_text(off)})" if off is not None else _t(d)


class IsoDetails:
    """ISO 9660 (mit Joliet, Rock Ridge, UDF, El Torito): Datenträger-Angaben, Zeiten mit Zeitzone, Inhalt."""

    name = "ISO-Abbild"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "iso"

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        import pycdlib

        r = AnalyzerResult()
        iso = pycdlib.PyCdlib()
        try:
            iso.open(str(f.path))
        except Exception as e:  # noqa: BLE001 – pycdlib wirft PyCdlibException und andere
            r.add(G_ISO, "Hinweis", f"nicht lesbar: {e}")
            return r
        try:
            key = self._volume(iso, r)
            items = self._files(iso, key, r)
            entries = [(path, size) for path, size, _ in items]
            chosen = _plan(f, ctx, r, G_ISO, entries, ORIGIN_ISO)
            for path, _ in chosen or []:
                dst = ctx.new_temp_path(path)
                try:
                    with open(dst, "wb") as out:
                        iso.get_file_from_iso_fp(out, **{key: path})
                except Exception as e:  # noqa: BLE001
                    r.add(G_ISO, "Nicht entpackbar", f"{path}: {e}")
                    continue
                size = dst.stat().st_size
                ctx.extracted_total += size
                r.children.append(EmbeddedItem(path.lstrip("/"), ORIGIN_ISO, size, path=dst))
        finally:
            iso.close()
        return r

    @staticmethod
    def _volume(iso, r: AnalyzerResult) -> str:
        pvd = iso.pvd
        systems = ["ISO 9660"]
        if iso.joliet_vd is not None:
            systems.append("Joliet (lange Windows-Namen)")
        if iso.rock_ridge:
            systems.append(f"Rock Ridge {iso.rock_ridge} (Unix-Rechte und -Namen)")
        has_udf = iso.has_udf()
        if has_udf:
            systems.append("UDF")
        if iso.eltorito_boot_catalog is not None:
            systems.append("El Torito (bootfähig)")
        r.add(G_ISO, "Dateisysteme", ", ".join(systems))
        r.add(G_ISO, "Größe laut Kopf", fmt.size(pvd.space_size * pvd.log_block_size))

        texts = (("System", pvd.system_identifier, RISK_INFO, CAT_SOFTWARE,
                  "Betriebssystem des erstellenden Rechners (z. B. Win32, LINUX, MACOS)"),
                 ("Datenträgername", pvd.volume_identifier, RISK_INFO, CAT_TEXT, "beim Erstellen gewählt"),
                 ("Datenträger-Serie", pvd.volume_set_identifier, RISK_INFO, CAT_TEXT, ""),
                 ("Herausgeber", pvd.publisher_identifier, RISK_WARN, CAT_PERSON,
                  "frei wählbarer Text; Brennprogramme setzen hier manchmal den Benutzernamen ein"),
                 ("Ersteller (Data Preparer)", pvd.preparer_identifier, RISK_WARN, CAT_PERSON,
                  "frei wählbarer Text; oft das Programm, manchmal der Name des Erstellers"),
                 ("Erstellt mit (Anwendung)", pvd.application_identifier, RISK_INFO, CAT_SOFTWARE, ""),
                 ("Copyright-Datei", pvd.copyright_file_identifier, RISK_INFO, CAT_TEXT, ""),
                 ("Zusammenfassungs-Datei", pvd.abstract_file_identifier, RISK_INFO, CAT_TEXT, ""),
                 ("Bibliografie-Datei", pvd.bibliographic_file_identifier, RISK_INFO, CAT_TEXT, ""))
        for label, value, risk, cat, note in texts:
            text = _iso_text(value)
            if text:
                r.add(G_ISO, label, text, risk=risk, cat=cat, note=note)
        offsets = []
        for label, d in (("Erstellt", pvd.volume_creation_date), ("Geändert", pvd.volume_modification_date),
                         ("Gültig ab", pvd.volume_effective_date), ("Läuft ab", pvd.volume_expiration_date)):
            when, off = _vd_date(d)
            if when:
                r.add(G_ISO, label, _dt_text(when, off), risk=RISK_INFO, cat=CAT_TIME,
                      note="Ortszeit des erstellenden Rechners mit Abstand zu UTC" if label == "Erstellt" else "")
                if off is not None and label == "Erstellt":
                    offsets.append(off)
        if offsets:
            r.add(G_ISO, "Zeitzone beim Erstellen", _tz_text(offsets[0]), risk=RISK_INFO, cat=CAT_TIME,
                  note="aus dem Erstellungsdatum des Datenträgers")
        if has_udf:
            try:
                upvd = iso.udf_main_descs.pvds[0]
                impl = bytes(upvd.impl_ident.identifier).rstrip(b"\x00").decode("latin-1").strip()
                if impl:
                    r.add(G_ISO, "UDF erstellt mit", impl.lstrip("*"), risk=RISK_INFO, cat=CAT_SOFTWARE)
                ts = upvd.recording_date
                if ts.year and ts.month:  # sonst ist kein Datum eingetragen
                    when = dt.datetime(ts.year, ts.month, ts.day, ts.hour, ts.minute, ts.second)
                    r.add(G_ISO, "UDF aufgenommen", _dt_text(when, ts.tz if -1440 < ts.tz < 1440 else None),
                          risk=RISK_INFO, cat=CAT_TIME)
            except (AttributeError, IndexError, ValueError, TypeError):
                r.unread(G_ISO, ["UDF"])
        if iso.rock_ridge:
            return "rr_path"
        if iso.joliet_vd is not None:
            return "joliet_path"
        return "iso_path"

    @staticmethod
    def _files(iso, key: str, r: AnalyzerResult) -> list[tuple[str, int, object]]:
        items: list[tuple[str, int, object]] = []
        dirs = 0
        broken: list[str] = []
        try:
            for dirname, subdirs, names in iso.walk(**{key: "/"}):
                dirs += len(subdirs)
                for n in names:
                    path = (dirname.rstrip("/") + "/" + n)
                    try:
                        rec = iso.get_record(**{key: path})
                    except Exception:  # noqa: BLE001 – pycdlib wirft sehr Verschiedenes
                        broken.append(path.lstrip("/"))
                        continue
                    items.append((path, int(getattr(rec, "data_length", 0) or 0), rec))
                    if len(items) >= 100000:
                        break
        except Exception as e:  # noqa: BLE001
            r.add(G_ISO, "Hinweis", f"Verzeichnis nicht vollständig lesbar: {e}")
        r.unread(G_ISO, broken)
        r.add(G_ISO, "Einträge", f"{len(items)} Dateien, {dirs} Ordner")
        total = sum(s for _, s, _ in items)
        r.add(G_ISO, "Größe der Dateien", fmt.size(total))

        dates, offs, owners = [], Counter(), Counter()
        lines = []
        for path, size, rec in items:
            when, off = _dr_date(getattr(rec, "date", None))
            parts = [fmt.size(size)]
            if when:
                dates.append(when)
                offs[off] += 1
                parts.append(f"geändert {_dt_text(when, off)}")
            rr = getattr(rec, "rock_ridge", None)
            px = getattr(getattr(rr, "dr_entries", None), "px_record", None) if rr else None
            if px is not None:
                owners[(px.posix_user_id, px.posix_group_id)] += 1
                parts.append(_mode(px.posix_file_mode, False))
                parts.append(f"UID {px.posix_user_id}/GID {px.posix_group_id}")
            lines.append((path.lstrip("/"), ", ".join(parts)))
        if dates:
            off = offs.most_common(1)[0][0]
            _range(r, G_ISO, "Zeitraum der Einträge", dates, f" ({_tz_text(off)})" if off is not None else "",
                   "Änderungszeiten der Dateien beim Erstellen des Abbilds")
            if len(offs) > 1:
                r.add(G_ISO, "Zeitzonen der Einträge", ", ".join(_tz_text(o) for o in offs if o is not None))
        if owners:
            vals = [f"UID {u}, GID {g}" + (f" ({c}×)" if len(owners) > 1 else "") for (u, g), c in
                    owners.most_common(5)]
            notes = [_UID_NOTE[u] for u, _ in owners if u in _UID_NOTE]
            r.add(G_ISO, "Besitzer (Unix-Nummern)", "; ".join(vals), risk=RISK_INFO if any(u for u, _ in owners) else "",
                  cat=CAT_LINK_ID, note="Nummer des Benutzerkontos, dem die Dateien gehörten (Rock Ridge)"
                  + (f"; {', '.join(notes)}" if notes else ""))
        for name, text in lines[:MAX_LIST]:
            r.add(G_ISO_LIST, name, text)
        if len(lines) > MAX_LIST:
            r.add(G_ISO_LIST, "…", f"weitere {len(lines) - MAX_LIST} Einträge nicht gelistet")
        return items
