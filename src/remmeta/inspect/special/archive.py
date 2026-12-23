"""Archive Teil 1 (V6a): ZIP, TAR, gzip/bzip2/xz – alles mit der Standardbibliothek.

- ZIP: Inhaltsliste mit Zeiten (Ortszeit des Packrechners und, falls gespeichert, UTC → Zeitzone), Besitzer-Nummern
  (Unix-UID/GID), Rechte, Kodierung der Namen, Kommentare, Packprogramm und Betriebssystem (Vermutung aus den Spuren)
- TAR: Format (ustar/GNU/PAX), Benutzer- und Gruppennamen, Zeiten (UTC), PAX-Zusatzdaten (Zugriffs-/Erstellzeit,
  erweiterte Attribute vom Mac, Inode), git-archive-Commit, Packprogramm
- gzip/bzip2/xz/zstd: Kopfdaten (gzip: Originalname, Zeit, Betriebssystem, Kommentar) und der entpackte Inhalt als
  eingebettete Datei, die die Rekursion weiter analysiert (aus .tar.gz wird so ein TAR, daraus die Dateien)

Die ZIP-Einträge selbst entpackt weiter ``universal/structure.py`` (gilt für alle ZIP-basierten Formate).
"""

from __future__ import annotations

import base64
import bz2
import datetime as dt
import lzma
import os
import stat
import struct
import tarfile
import zipfile
import zlib
from collections import Counter
from urllib.parse import unquote

from .. import fmt
from ..base import Context, FileInput, ZIP_ERRORS
from ..formats import ZIP_KINDS, ZIP_METHODS, ZIP_SYSTEMS
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult, EmbeddedItem
from ..sensitive import CAT_LINK_ID, CAT_PATH, CAT_PERSON, CAT_SOFTWARE, CAT_TEXT, CAT_TIME
from ..universal.appledouble import describe_xattr

G_ZIP = "ZIP-Archiv"
G_ZIP_LIST = "ZIP-Inhalt"
G_TAR = "TAR-Archiv"
G_TAR_LIST = "TAR-Inhalt"
G_PACKED = "Komprimierte Datei"
MAX_LIST = 300  # Einträge in der Inhaltsliste
ORIGIN_TAR = "TAR-Eintrag"
ORIGIN_GZIP_NAME = "gzip-Inhalt"  # Name stammt aus dem gzip-Kopf (echter Originalname)
ORIGIN_UNPACKED = "Entpackter Inhalt"
REAL_NAME_ORIGINS = ("ZIP-Eintrag", ORIGIN_TAR, ORIGIN_GZIP_NAME, "7z-Eintrag", "RAR-Eintrag", "CAB-Eintrag",
                     "ISO-Eintrag")  # für die Deutung des Dateinamens

_UID_NOTE = {0: "0 = root bzw. Windows (libarchive)", 501: "501 = erstes Benutzerkonto auf einem Mac",
             1000: "1000 = erstes Benutzerkonto unter Linux"}
_GENERIC_USERS = {"", "root", "wheel", "nobody", "nogroup", "users", "staff", "admin", "0"}


def _utc(ts: float | int | None) -> dt.datetime | None:
    try:
        return dt.datetime.fromtimestamp(ts, dt.UTC) if ts else None
    except (OverflowError, OSError, ValueError):
        return None


def _filetime(v: int) -> dt.datetime | None:
    return _utc((v - 116444736000000000) / 1e7) if v else None


def _dos(zi) -> dt.datetime | None:
    """DOS-Zeit eines ZIP-Eintrags; None, wenn sie kein gültiges Datum ist (beschädigte Kopfdaten)."""
    try:
        return dt.datetime(*zi.date_time)
    except ValueError:
        return None


def _t(d: dt.datetime | None) -> str:
    return f"{d:%Y-%m-%d %H:%M:%S}" if d else "?"


def _tz_text(minutes: int) -> str:
    h, m = divmod(abs(minutes), 60)
    return f"UTC{'+' if minutes >= 0 else '-'}{h:02d}:{m:02d}"


def _mode(mode: int, is_dir: bool) -> str:
    return stat.filemode((mode & 0o7777) | (stat.S_IFDIR if is_dir else stat.S_IFREG))


# --- ZIP ------------------------------------------------------------------------------------------------------------

def _zip_extras(extra: bytes) -> dict:
    """Bekannte Zusatzfelder eines ZIP-Eintrags (zentral oder lokal)."""
    out: dict = {"ids": []}
    p = 0
    while p + 4 <= len(extra):
        hid, n = struct.unpack_from("<HH", extra, p)
        d = extra[p + 4:p + 4 + n]
        out["ids"].append(hid)
        try:
            if hid == 0x5455 and d:  # Extended Timestamp (UTC): mtime, atime, ctime je nach Flags
                flags, q = d[0], 1
                for bit, key in ((1, "mtime"), (2, "atime"), (4, "ctime")):
                    if flags & bit and q + 4 <= len(d):
                        out[key] = _utc(struct.unpack_from("<I", d, q)[0])
                        q += 4
            elif hid == 0x7875 and len(d) >= 3:  # Info-ZIP Unix (UID/GID beliebiger Länge)
                us = d[1]
                gs = d[2 + us]
                out["uid"] = int.from_bytes(d[2:2 + us], "little")
                out["gid"] = int.from_bytes(d[3 + us:3 + us + gs], "little")
            elif hid == 0x5855 and len(d) >= 8:  # alter Info-ZIP-Unix-Block
                at, mt = struct.unpack_from("<II", d, 0)
                out.setdefault("atime", _utc(at))
                out.setdefault("mtime", _utc(mt))
                if len(d) >= 12:
                    out["uid"], out["gid"] = struct.unpack_from("<HH", d, 8)
            elif hid == 0x000A and len(d) >= 32:  # NTFS-Zeiten (Windows, 7-Zip, WinRAR)
                q = 4
                while q + 4 <= len(d):
                    tag, size = struct.unpack_from("<HH", d, q)
                    if tag == 1 and size >= 24:
                        mt, at, ct = struct.unpack_from("<QQQ", d, q + 4)
                        out["mtime"], out["atime"], out["created"] = _filetime(mt), _filetime(at), _filetime(ct)
                        out["ntfs"] = True
                    q += 4 + size
            elif hid == 0x7075 and len(d) > 5:  # Unicode-Pfad
                out["upath"] = d[5:].decode("utf-8", "replace")
            elif hid == 0x6375 and len(d) > 5:
                out["ucomment"] = d[5:].decode("utf-8", "replace")
        except (IndexError, struct.error):
            pass
        p += 4 + n
    return out


def _local_extra(data, zi: zipfile.ZipInfo) -> bytes:
    """Zusatzfeld aus dem lokalen Kopf (dort stehen bei Info-ZIP auch Zugriffs- und Statuszeit)."""
    o = zi.header_offset
    if o + 30 > len(data) or bytes(data[o:o + 4]) != b"PK\x03\x04":
        return b""
    n, m = struct.unpack_from("<HH", data, o + 26)
    return bytes(data[o + 30 + n:o + 30 + n + m])


def _zip_name(zi: zipfile.ZipInfo, ex: dict) -> tuple[str, str]:
    """(Name, Kodierung). Ohne UTF-8-Kennzeichen liest zipfile CP437; Mac/Linux-Programme schreiben aber oft UTF-8."""
    if zi.flag_bits & 0x800:
        return zi.filename, "utf8"
    if ex.get("upath"):
        return ex["upath"], "upath"
    if zi.filename.isascii():
        return zi.filename, "ascii"
    raw = zi.filename.encode("cp437", "replace")
    try:
        return raw.decode("utf-8"), "utf8-unmarked"
    except UnicodeDecodeError:
        return zi.filename, "codepage"


def _zip_packer(infos: list[zipfile.ZipInfo], exs: list[dict], names: list[str]) -> list[str]:
    """Vermutetes Packprogramm aus typischen Spuren."""
    hints: list[str] = []
    ids = {i for ex in exs for i in ex["ids"]}
    systems = Counter(zi.create_system for zi in infos)
    versions = Counter(zi.create_version for zi in infos)
    uids = {ex.get("uid") for ex in exs if "uid" in ex}
    modes = {(zi.external_attr >> 16) & 0o777 for zi in infos if zi.external_attr >> 16}
    if any(n.startswith("__MACOSX/") for n in names):
        hints.append("macOS Finder („Komprimieren“) bzw. ditto – erkennbar am Ordner __MACOSX")
    elif systems.get(3) and uids and uids <= {0} and modes and modes <= {0o666, 0o777} and 0x5455 in ids:
        hints.append("Windows 11 Explorer („In ZIP-Datei komprimieren“) oder tar.exe – beide nutzen libarchive "
                     "(Unix-Rechte 666/777, UID 0)")
    elif systems.get(3) and uids & {501, 502, 503} and versions.most_common(1)[0][0] in (20, 21):
        hints.append("macOS (Finder/ditto ohne Zusatzdaten)")
    elif systems.get(3) and versions.most_common(1)[0][0] == 30 and 0x5455 in ids:
        hints.append("Info-ZIP „zip“ (Kommandozeile unter Linux/macOS)")
    if 0x000A in ids and versions.most_common(1)[0][0] == 31:
        hints.append("WinRAR (Packprogramm-Version 3.1 mit NTFS-Zeitstempeln)")
    elif 0x000A in ids and versions.most_common(1)[0][0] >= 63:
        hints.append("7-Zip oder ein ähnliches Windows-Programm (NTFS-Zeitstempel)")
    elif 0x000A in ids:
        hints.append("Windows-Programm mit NTFS-Zeitstempeln (z. B. WinRAR, 7-Zip)")
    if 0xCAFE in ids:
        hints.append("Java „jar“")
    if 0xD935 in ids:
        hints.append("Android-Werkzeuge (zipalign/apksigner)")
    if not hints and systems.get(0) and not ids and modes:
        hints.append("Python (zipfile) oder eine ähnliche Programmbibliothek – Unix-Rechte trotz Kennung „MS-DOS“")
    elif not hints and systems.get(3) and not ids and any(
            0 < zi.external_attr >> 16 < 0o1000 for zi in infos):
        hints.append("Python (zipfile) oder eine ähnliche Programmbibliothek – Unix-Rechte ohne Angabe der Dateiart")
    elif not hints and systems.get(0) and not ids and versions.most_common(1)[0][0] == 20 and \
            all(zi.flag_bits & 0x800 == 0 for zi in infos):
        hints.append("älterer Windows-Explorer (ZIP-komprimierter Ordner) oder eine einfache Bibliothek")
    return hints


class ZipDetails:
    """ZIP-Archive: Inhaltsliste, Zeiten, Zeitzone, Besitzer, Kodierung, Kommentare, Packprogramm."""

    name = "ZIP-Archiv"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind in ZIP_KINDS

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        try:
            zf = zipfile.ZipFile(f.path)
        except ZIP_ERRORS as e:
            r.add(G_ZIP, "Hinweis", f"nicht lesbar: {e}")
            return r
        with zf:
            infos = zf.infolist()
            comment = zf.comment
        full = f.kind.family == "archive"  # Office, OpenDocument usw.: nur Zeitzone und Kommentare
        data = f.data
        exs = []
        for zi in infos:
            ex = _zip_extras(zi.extra)
            local = _zip_extras(_local_extra(data, zi))
            for k, v in local.items():
                if k != "ids" and v is not None and ex.get(k) is None:
                    ex[k] = v
            ex["ids"] = sorted(set(ex["ids"]) | set(local["ids"]))
            exs.append(ex)
        named = [_zip_name(zi, ex) for zi, ex in zip(infos, exs)]
        names = [n for n, _ in named]

        # Zeitzone: Ortszeit (DOS-Zeit) gegen UTC aus den Zusatzfeldern
        offsets = []
        for zi, ex in zip(infos, exs):
            if ex.get("mtime") and (local := _dos(zi)):
                diff = (local - ex["mtime"].replace(tzinfo=None)).total_seconds()
                offsets.append(round(diff / 900) * 15)
        tz = None
        if offsets:
            common, n = Counter(offsets).most_common(1)[0]
            if abs(common) <= 14 * 60:
                tz = common
                note = "Ortszeit der Einträge minus ihre UTC-Zeit"
                if len(set(offsets)) > 1:
                    note += f"; abweichend: {', '.join(_tz_text(o) for o in sorted(set(offsets) - {common}))} " \
                            "(Sommer-/Winterzeit oder anderer Rechner)"
                r.add(G_ZIP, "Zeitzone beim Packen", _tz_text(common), risk=RISK_INFO, cat=CAT_TIME, note=note)
        if comment:
            r.add(G_ZIP, "Archiv-Kommentar", comment.decode("utf-8", "replace")[:2000], risk=RISK_WARN, cat=CAT_TEXT)
        for (name, _), zi, ex in zip(named, infos, exs):
            text = ex.get("ucomment") or (zi.comment.decode("utf-8", "replace") if zi.comment else "")
            if text:
                r.add(G_ZIP, f"Kommentar zu {name}", text[:500], risk=RISK_WARN, cat=CAT_TEXT)
        owners = Counter((ex["uid"], ex.get("gid")) for ex in exs if "uid" in ex)
        if owners and (full or any(u for u, _ in owners)):
            vals = [f"UID {u}, GID {g}" + (f" ({c}×)" if len(owners) > 1 else "") for (u, g), c in owners.most_common(5)]
            notes = [_UID_NOTE[u] for u, _ in owners if u in _UID_NOTE]
            r.add(G_ZIP, "Besitzer (Unix-Nummern)", "; ".join(vals), risk=RISK_INFO if any(u for u, _ in owners) else "",
                  cat=CAT_LINK_ID, note="Nummer des Benutzerkontos, das die Dateien besaß" +
                  (f"; {', '.join(notes)}" if notes else ""))
        if not full:
            return r

        files = [zi for zi in infos if not zi.is_dir()]
        r.add(G_ZIP, "Einträge", f"{len(files)} Dateien, {len(infos) - len(files)} Ordner")
        total = sum(zi.file_size for zi in files)
        packed = sum(zi.compress_size for zi in files)
        r.add(G_ZIP, "Größe entpackt", fmt.size(total) + (f" (Verhältnis {total / packed:.1f} : 1)" if packed else ""))
        methods = Counter(ZIP_METHODS.get(zi.compress_type, str(zi.compress_type)) for zi in files)
        if methods:
            r.add(G_ZIP, "Kompression", ", ".join(f"{m} ({n}×)" for m, n in methods.most_common()))
        packer = _zip_packer(infos, exs, names)
        # libarchive unter Windows speichert als ctime die Erstellzeit (unter Unix: letzte Statusänderung)
        ctime_label = "erstellt" if any("Windows 11" in h for h in packer) else "Status geändert"
        for hint in packer or ["nicht erkannt"]:
            r.add(G_ZIP, "Packprogramm (Vermutung)", hint, risk=RISK_INFO if hint != "nicht erkannt" else "",
                  cat=CAT_SOFTWARE)
        systems = Counter(ZIP_SYSTEMS.get(zi.create_system, f"Nr. {zi.create_system}") for zi in infos)
        r.add(G_ZIP, "Gepackt unter", ", ".join(f"{s} ({n}×)" if len(systems) > 1 else s for s, n in systems.items()),
              risk=RISK_INFO, cat=CAT_SOFTWARE, note="Betriebssystem laut Eintrag „version made by“")
        vers = Counter((zi.create_version, zi.extract_version) for zi in infos)
        if vers:  # leeres Archiv: keine Einträge
            (cv, ev), _ = vers.most_common(1)[0]
            r.add(G_ZIP, "ZIP-Versionen", f"Packprogramm {cv // 10}.{cv % 10}, zum Entpacken nötig {ev // 10}.{ev % 10}")
        if b"PK\x06\x06" in bytes(data[-(1 << 16) - 100:]):
            r.add(G_ZIP, "ZIP64", "ja", note="Erweiterung für mehr als 65 535 Einträge oder Dateien über 4 GB")
        encs = Counter(e for _, e in named)
        enc_text = {"utf8": "UTF-8 (gekennzeichnet)", "upath": "zusätzlicher Unicode-Pfad (Info-ZIP)",
                    "ascii": "nur ASCII", "utf8-unmarked": "UTF-8 ohne Kennzeichen (typisch macOS/Linux)",
                    "codepage": "DOS-Codepage (Windows, z. B. CP850 Westeuropa) – verrät die Spracheinstellung"}
        r.add(G_ZIP, "Kodierung der Namen", ", ".join(enc_text[e] for e in encs))
        modes = Counter(oct((zi.external_attr >> 16) & 0o777)[2:] + (" (Ordner)" if zi.is_dir() else "")
                        for zi in infos if zi.external_attr >> 16)
        if modes:
            r.add(G_ZIP, "Unix-Rechte", ", ".join(f"{m} ({n}×)" for m, n in modes.most_common(6)))
        dos = [d for d in map(_dos, infos) if d]
        if dos and all(d.date() == dt.date(1980, 1, 1) for d in dos):
            r.add(G_ZIP, "Zeitstempel", "alle 1980-01-01 – das Packprogramm hat die Zeiten bewusst weggelassen")
        elif dos:
            lo, hi = min(dos), max(dos)
            r.add(G_ZIP, "Zeitraum der Einträge", f"{_t(lo)} bis {_t(hi)}"
                  + (f" ({_tz_text(tz)})" if tz is not None else " (Ortszeit des Packrechners)"),
                  risk=RISK_INFO, cat=CAT_TIME, note="Änderungszeiten der Dateien beim Packen")
        created = [ex["created"] for ex in exs if ex.get("created")]
        if created:
            r.add(G_ZIP, "Erstellt (NTFS, frühester)", f"{_t(min(created))} UTC", risk=RISK_INFO, cat=CAT_TIME,
                  note="Erstellzeit der Originaldateien auf dem Windows-Rechner")
        enc = [n for (n, _), zi in zip(named, infos) if zi.flag_bits & 1]
        if enc:
            aes = sum(1 for ex in exs if 0x9901 in ex["ids"])
            r.add(G_ZIP, "Verschlüsselt", f"{len(enc)} Einträge ({'AES' if aes else 'ZipCrypto (schwach)'})",
                  note="Namen, Größen und Zeiten sind trotzdem lesbar")
        mac = [n for n in names if n.startswith("__MACOSX/") or "/._" in "/" + n or n.endswith(".DS_Store")]
        if mac:
            r.add(G_ZIP, "macOS-Zusatzdaten", f"{len(mac)} Einträge (__MACOSX, ._-Dateien, .DS_Store)", risk=RISK_INFO,
                  note="enthalten erweiterte Attribute der Originaldateien, z. B. Download-Herkunft; siehe die "
                       "eingebetteten ._-Dateien")

        for (name, _), zi, ex in list(zip(named, infos, exs))[:MAX_LIST]:
            parts = ["Ordner" if zi.is_dir() else fmt.size(zi.file_size)]
            local = _dos(zi)
            if ex.get("mtime"):
                parts.append(f"geändert {_t(local)} (UTC {_t(ex['mtime'])})")
            else:
                parts.append(f"geändert {_t(local)}")
            if ex.get("created"):
                parts.append(f"erstellt {_t(ex['created'])} UTC")
            if ex.get("atime"):
                parts.append(f"Zugriff {_t(ex['atime'])} UTC")
            if ex.get("ctime"):
                parts.append(f"{ctime_label} {_t(ex['ctime'])} UTC")
            if zi.external_attr >> 16:
                parts.append(_mode(zi.external_attr >> 16, zi.is_dir()))
            if "uid" in ex:
                parts.append(f"UID {ex['uid']}/GID {ex.get('gid')}")
            if zi.flag_bits & 1:
                parts.append("verschlüsselt")
            r.add(G_ZIP_LIST, name, ", ".join(parts))
        if len(infos) > MAX_LIST:
            r.add(G_ZIP_LIST, "…", f"weitere {len(infos) - MAX_LIST} Einträge nicht gelistet")
        return r


# --- TAR ------------------------------------------------------------------------------------------------------------

_TAR_TYPES = {tarfile.DIRTYPE: "Ordner", tarfile.SYMTYPE: "Verknüpfung", tarfile.LNKTYPE: "harter Link",
              tarfile.CHRTYPE: "Gerät", tarfile.BLKTYPE: "Gerät", tarfile.FIFOTYPE: "FIFO"}


def _tar_magic(data) -> str:
    m = bytes(data[257:265])
    if m == b"ustar  \x00":
        return "GNU tar"
    if m[:6] == b"ustar\x00":
        return "POSIX ustar"
    return "altes Unix-Format (v7)"


def _pax_xattr(key: str, value: str) -> tuple[str, bytes] | None:
    """Erweitertes Attribut aus einem PAX-Schlüssel (libarchive: Name URL-kodiert, Wert Base64; GNU/star: roh)."""
    if key.startswith("LIBARCHIVE.xattr."):
        try:
            raw = base64.b64decode(value + "=" * (-len(value) % 4))
        except ValueError:
            raw = value.encode("utf-8", "surrogateescape")
        return unquote(key[len("LIBARCHIVE.xattr."):]), raw
    if key.startswith("SCHILY.xattr."):
        return key[len("SCHILY.xattr."):], value.encode("utf-8", "surrogateescape")
    return None


class TarDetails:
    """TAR: Format, Besitzer (Namen!), Zeiten, PAX-Zusatzdaten, Packprogramm; Dateien als eingebettete Dateien."""

    name = "TAR-Archiv"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "tar"

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        try:
            tf = tarfile.open(f.path, "r:")
        except (tarfile.TarError, OSError, ValueError) as e:
            r.add(G_TAR, "Hinweis", f"nicht lesbar: {e}")
            return r
        with tf:
            members = []
            try:
                for m in tf:
                    members.append(m)
                    if len(members) > 100000:
                        break
            except (tarfile.TarError, OSError, ValueError, EOFError) as e:
                why = "Archiv endet vorzeitig (abgeschnitten?)" if "end of data" in str(e) else str(e)
                r.add(G_TAR, "Hinweis", f"nach {len(members)} Einträgen nicht weiter lesbar: {why}",
                      note="weitere Einträge können fehlen")
            else:
                self._check_end(f, members, r)
            self._summary(f, tf, members, r)
            self._children(f, ctx, tf, members, r)
        return r

    @staticmethod
    def _check_end(f: FileInput, members: list[tarfile.TarInfo], r: AnalyzerResult) -> None:
        """Abgeschnittenes TAR: tarfile hört dann still auf. Nach dem letzten Eintrag müssen Nullblöcke folgen."""
        if not members or len(members) > 100000:
            return
        last = members[-1]
        end = last.offset_data + (-(-last.size // 512) * 512 if last.isreg() else 0)
        if end > f.size:
            r.add(G_TAR, "Hinweis", f"Archiv endet mitten in „{last.name}“ (abgeschnitten?)")
        elif f.size - end < 1024 or any(bytes(f.data[end:end + 1024])):
            r.add(G_TAR, "Hinweis", "Ende-Markierung fehlt – das Archiv ist vermutlich abgeschnitten, "
                  "weitere Einträge können fehlen")

    def _summary(self, f: FileInput, tf: tarfile.TarFile, members: list[tarfile.TarInfo], r: AnalyzerResult) -> None:
        magic = _tar_magic(f.data)
        pax = any(m.pax_headers for m in members) or bool(tf.pax_headers)
        r.add(G_TAR, "Format", magic + (" mit PAX-Erweiterungen" if pax else ""))
        files = [m for m in members if m.isfile()]
        r.add(G_TAR, "Einträge", f"{len(files)} Dateien, {sum(m.isdir() for m in members)} Ordner"
              + (f", {len(members) - len(files) - sum(m.isdir() for m in members)} andere" if
                 len(members) - len(files) - sum(m.isdir() for m in members) else ""))
        r.add(G_TAR, "Größe entpackt", fmt.size(sum(m.size for m in files)))

        # Besitzer: Namen sind der eigentliche Fund (Kontoname des Packenden)
        users = Counter((m.uname, m.uid) for m in members)
        groups = Counter((m.gname, m.gid) for m in members)
        for (name, uid), n in users.most_common(5):
            personal = name not in _GENERIC_USERS
            r.add(G_TAR, "Benutzer", f"{name or '(kein Name)'} (UID {uid})" + (f", {n}×" if len(users) > 1 else ""),
                  risk=RISK_WARN if personal else RISK_INFO, cat=CAT_PERSON if personal else CAT_LINK_ID,
                  note="Name des Benutzerkontos, dem die Dateien beim Packen gehörten"
                  + (f"; {_UID_NOTE[uid]}" if uid in _UID_NOTE else ""))
        for (name, gid), n in groups.most_common(3):
            note = "„staff“ ist die Standardgruppe auf dem Mac" if name == "staff" else ""
            r.add(G_TAR, "Gruppe", f"{name or '(kein Name)'} (GID {gid})" + (f", {n}×" if len(groups) > 1 else ""),
                  risk=RISK_INFO if name not in _GENERIC_USERS else "", cat=CAT_PERSON if name not in _GENERIC_USERS
                  else "", note=note)
        times = [m.mtime for m in members if m.mtime]
        if times:
            r.add(G_TAR, "Zeitraum der Einträge", f"{_t(_utc(min(times)))} bis {_t(_utc(max(times)))} UTC",
                  risk=RISK_INFO, cat=CAT_TIME, note="Änderungszeiten der Dateien beim Packen")
        modes = Counter(oct(m.mode & 0o7777)[2:] + (" (Ordner)" if m.isdir() else "") for m in members)
        if modes:
            r.add(G_TAR, "Unix-Rechte", ", ".join(f"{k} ({n}×)" for k, n in modes.most_common(6)))

        # Globale PAX-Daten: git archive schreibt den Commit als Kommentar
        packer = []
        for key, value in tf.pax_headers.items():
            if key == "comment" and len(value.strip()) == 40 and all(c in "0123456789abcdef" for c in value.strip()):
                r.add(G_TAR, "Git-Commit", value.strip(), risk=RISK_INFO, cat=CAT_LINK_ID,
                      note="erzeugt mit „git archive“: Stand des Projekts, aus dem das Archiv stammt")
                packer.append("git archive")
            else:
                r.add(G_TAR, f"PAX global: {key}", value[:500], risk=RISK_INFO, cat=CAT_TEXT)
        keys = Counter(k for m in members for k in m.pax_headers)
        xattrs: list[tuple[str, str, str, bool]] = []
        created, atimes = [], []
        for m in members:
            for key, value in m.pax_headers.items():
                x = _pax_xattr(key, value)
                if x and len(xattrs) < 50:
                    txt, note, sensitive = describe_xattr(*x)
                    xattrs.append((m.name, x[0], txt, sensitive))
                elif key == "LIBARCHIVE.creationtime":
                    created.append(float(value))
                elif key == "atime":
                    atimes.append(float(value))
        if any(k.startswith("LIBARCHIVE.") for k in keys) or any(g == "staff" for g, _ in groups):
            packer.append("bsdtar/libarchive (Standard-„tar“ auf macOS, auch Windows 10/11)")
        if magic == "GNU tar":
            packer.append("GNU tar (Standard unter Linux)")
        elif not packer and members and magic == "POSIX ustar" and all(not m.uname and not m.uid for m in members) \
                and {m.mode & 0o777 for m in members} <= {0o666, 0o777}:
            packer.append("Windows tar.exe (libarchive) – Rechte 666/777, kein Benutzername")
        if any(m.name.split("/")[-1].startswith("._") for m in members):
            r.add(G_TAR, "macOS-Zusatzdaten", f"{sum(m.name.split('/')[-1].startswith('._') for m in members)} "
                  "._-Dateien (erweiterte Attribute der Originaldateien)", risk=RISK_INFO)
            packer.append("macOS")
        for p in dict.fromkeys(packer) or ["nicht erkannt"]:
            r.add(G_TAR, "Packprogramm (Vermutung)", p, risk=RISK_INFO if p != "nicht erkannt" else "",
                  cat=CAT_SOFTWARE)
        if created:
            r.add(G_TAR, "Erstellt (frühester)", f"{_t(_utc(min(created)))} UTC", risk=RISK_INFO, cat=CAT_TIME,
                  note="Erstellzeit der Originaldateien (libarchive)")
        if atimes:
            r.add(G_TAR, "Letzter Zugriff (spätester)", f"{_t(_utc(max(atimes)))} UTC", risk=RISK_INFO, cat=CAT_TIME)
        if any(k.startswith("SCHILY.dev") or k == "SCHILY.ino" for k in keys):
            r.add(G_TAR, "Geräte- und Inode-Nummern", "gespeichert (SCHILY.dev/ino)",
                  note="ordnen die Dateien einem bestimmten Datenträger zu")
        for name, attr, txt, sensitive in xattrs:
            r.add(G_TAR, f"Attribut {attr}", f"{name}: {txt}", risk=RISK_WARN if sensitive else RISK_INFO,
                  cat=CAT_LINK_ID)
            if attr in ("com.apple.quarantine", "com.apple.metadata:kMDItemWhereFroms"):
                r.warnings.append(f"Download-Herkunft im TAR gespeichert ({name})")
        other = sorted(k for k in keys if not k.startswith(("LIBARCHIVE.xattr.", "SCHILY.xattr.")) and
                       k not in ("path", "linkpath", "size", "mtime", "atime", "ctime", "uid", "gid", "uname",
                                 "gname", "LIBARCHIVE.creationtime"))
        if other:
            r.add(G_TAR, "Weitere PAX-Schlüssel", ", ".join(other[:30]))

        for m in members[:MAX_LIST]:
            parts = [_TAR_TYPES.get(m.type, fmt.size(m.size))]
            parts.append(f"geändert {_t(_utc(m.mtime))} UTC" if m.mtime else "ohne Zeit")
            for key, label in (("LIBARCHIVE.creationtime", "erstellt"), ("atime", "Zugriff"),
                               ("ctime", "Status geändert")):
                if key in m.pax_headers:
                    try:
                        parts.append(f"{label} {_t(_utc(float(m.pax_headers[key])))} UTC")
                    except ValueError:
                        pass
            parts.append(_mode(m.mode, m.isdir()))
            parts.append(f"{m.uname or m.uid}:{m.gname or m.gid}")
            if m.issym() or m.islnk():
                parts.append(f"→ {m.linkname}")
            r.add(G_TAR_LIST, m.name, ", ".join(parts))
        if len(members) > MAX_LIST:
            r.add(G_TAR_LIST, "…", f"weitere {len(members) - MAX_LIST} Einträge nicht gelistet")

    def _children(self, f: FileInput, ctx: Context, tf: tarfile.TarFile, members: list[tarfile.TarInfo],
                  r: AnalyzerResult) -> None:
        lim = ctx.options.limits
        extract = ctx.options.recurse and f.depth < lim.max_depth
        for m in members:
            if not m.isfile():
                continue
            if len(r.children) >= lim.max_children:
                r.warnings.append(f"Nur die ersten {lim.max_children} TAR-Einträge analysiert")
                break
            if not extract:
                r.children.append(EmbeddedItem(m.name, ORIGIN_TAR, m.size))
                continue
            if m.size > lim.max_child_size or ctx.extracted_total + m.size > lim.max_total_extracted:
                r.add(G_TAR, "Nicht entpackt (Limit)", f"{m.name} ({fmt.size(m.size)})")
                continue
            dst = ctx.new_temp_path(m.name)
            try:
                src = tf.extractfile(m)
                if src is None:
                    continue
                with src, open(dst, "wb") as out:
                    copied = _copy(src, out, m.size + 1)
            except (tarfile.TarError, OSError, EOFError) as e:
                r.add(G_TAR, "Nicht entpackbar", f"{m.name}: {e}")
                continue
            ctx.extracted_total += copied
            r.children.append(EmbeddedItem(m.name, ORIGIN_TAR, copied, path=dst))


def _copy(src, out, cap: int) -> int:
    total = 0
    while total < cap:
        chunk = src.read(min(1 << 20, cap - total))
        if not chunk:
            break
        out.write(chunk)
        total += len(chunk)
    return total


# --- gzip, bzip2, xz ------------------------------------------------------------------------------------------------

_GZIP_OS = {0: "FAT (Windows/DOS)", 1: "Amiga", 3: "Unix (Linux/macOS)", 7: "Macintosh (klassisch)",
            10: "TOPS-20", 11: "NTFS (Windows)", 13: "Acorn", 255: "unbekannt (nicht angegeben)"}
_XZ_CHECKS = {0: "keine", 1: "CRC32", 4: "CRC64", 10: "SHA-256"}
_TAR_SUFFIX = {".tgz": ".tar", ".taz": ".tar", ".tbz2": ".tar", ".tbz": ".tar", ".txz": ".tar", ".tzst": ".tar"}
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


def _zstd():
    """zstd-Modul: ab Python 3.14 in der Standardbibliothek, davor backports.zstd (kommt mit py7zr)."""
    try:
        from compression import zstd  # type: ignore[import-not-found]
    except ImportError:
        from backports import zstd  # type: ignore[no-redef]
    return zstd


def _zstd_skippable(b, pos: int) -> int | None:
    """Länge eines „skippable frame“ (Zusatzdaten ohne Inhalt) ab ``pos`` oder None."""
    if pos + 8 <= len(b) and b[pos] & 0xF0 == 0x50 and bytes(b[pos + 1:pos + 4]) == b"\x2a\x4d\x18":
        return 8 + struct.unpack_from("<I", b, pos + 4)[0]
    return None


def _gzip_header(b, pos: int) -> tuple[dict, int]:
    """Kopf eines gzip-Teils ab ``pos`` → (Angaben, Beginn der Deflate-Daten)."""
    if bytes(b[pos:pos + 3]) != b"\x1f\x8b\x08" or pos + 10 > len(b):
        raise ValueError("kein gzip-Kopf")
    flg, mtime, xfl, os_ = b[pos + 3], *struct.unpack_from("<I", b, pos + 4), b[pos + 8], b[pos + 9]
    h: dict = {"mtime": mtime, "xfl": xfl, "os": os_, "flags": flg}
    p = pos + 10
    if flg & 4:
        n = struct.unpack_from("<H", b, p)[0]
        extra = bytes(b[p + 2:p + 2 + n])
        ids, q = [], 0
        while q + 4 <= len(extra):
            ids.append(extra[q:q + 2].decode("latin-1"))
            q += 4 + struct.unpack_from("<H", extra, q + 2)[0]
        h["extra"] = ids or [f"{n} Bytes"]
        p += 2 + n
    for bit, key in ((8, "name"), (16, "comment")):
        if flg & bit:
            e = b.find(b"\x00", p, min(len(b), p + 65536))
            if e < 0:
                raise ValueError("gzip-Kopf abgeschnitten")
            h[key] = bytes(b[p:e]).decode("latin-1")
            p = e + 1
    if flg & 2:
        h["hcrc"] = True
        p += 2
    return h, p


class _Sink:
    """Schreibt entpackte Daten mit Obergrenze; merkt sich, ob sie überschritten wurde."""

    def __init__(self, path, cap: int):
        self.out = open(path, "wb") if path else None
        self.cap = cap
        self.size = 0
        self.over = False

    def write(self, chunk: bytes) -> bool:
        self.size += len(chunk)
        if self.size > self.cap:
            self.over = True
            return False
        if self.out:
            self.out.write(chunk)
        return True

    def close(self) -> None:
        if self.out:
            self.out.close()


def _feed(decomp, chunk: bytes, sink: _Sink) -> bool:
    """Entpackt einen Block in Häppchen (Schutz vor Bomben); False = Obergrenze überschritten."""
    if hasattr(decomp, "unconsumed_tail"):  # zlib
        data = chunk
        while True:
            if not sink.write(decomp.decompress(data, 1 << 22)):
                return False
            data = decomp.unconsumed_tail
            if not data or decomp.eof:
                return True
    if not sink.write(decomp.decompress(chunk, 1 << 22)):
        return False
    while not decomp.eof and not decomp.needs_input:
        if not sink.write(decomp.decompress(b"", 1 << 22)):
            return False
    return True


def _inflate(b, start: int, decomp, sink: _Sink) -> int | None:
    """Füttert ``decomp`` ab ``start``, bis der Datenstrom endet. Rückgabe: Ende des Stroms (oder None)."""
    pos = start
    while pos < len(b):
        chunk = bytes(b[pos:pos + (1 << 20)])
        if not _feed(decomp, chunk, sink):
            return None
        pos += len(chunk)
        if decomp.eof:
            return pos - len(decomp.unused_data)
    return None


class Compressed:
    """gzip, bzip2, xz, zstd: Kopfdaten und entpackter Inhalt (wird als eingebettete Datei weiter analysiert)."""

    name = "Komprimierte Datei"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind in ("gzip", "bzip2", "xz", "zstd") and f.size > 0

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        lim = ctx.options.limits
        extract = ctx.options.recurse and f.depth < lim.max_depth
        b = f.data
        kind = f.kind.kind
        first: dict = {}
        dict_id = 0
        if kind == "gzip":
            try:
                first, _ = _gzip_header(b, 0)
            except (ValueError, struct.error) as e:
                r.add(G_PACKED, "Hinweis", f"gzip-Kopf nicht lesbar: {e}")
                return r
            self._gzip_fields(first, r)
        elif kind == "bzip2":
            level = chr(b[3]) if len(b) > 3 else "?"
            r.add(G_PACKED, "Format", f"bzip2, Blockgröße {level}00 kB (Stufe {level})")
        elif kind == "zstd":
            dict_id = self._zstd_fields(b, r)
        else:
            check = b[7] & 0x0F if len(b) > 7 else -1
            r.add(G_PACKED, "Format", f"xz (LZMA2), Prüfsumme {_XZ_CHECKS.get(check, check)}")

        cap = min(lim.max_child_size, max(0, lim.max_total_extracted - ctx.extracted_total))
        out_name, origin = self._child_name(f, first)
        dst = ctx.new_temp_path(out_name) if extract else None
        sink = _Sink(dst, cap)
        streams, pos, headers, broken, skipped = 0, 0, [], "", 0
        try:
            while pos < len(b):
                if kind == "gzip":
                    if bytes(b[pos:pos + 2]) != b"\x1f\x8b":
                        break
                    h, start = _gzip_header(b, pos)
                    headers.append(h)
                    end = _inflate(b, start, zlib.decompressobj(-15), sink)
                    end = None if end is None else end + 8  # CRC32 und Länge
                elif kind == "bzip2":
                    if bytes(b[pos:pos + 3]) != b"BZh":
                        break
                    end = _inflate(b, pos, bz2.BZ2Decompressor(), sink)
                elif kind == "zstd":
                    skip = _zstd_skippable(b, pos)
                    if skip is not None:
                        skipped += 1
                        pos += skip
                        continue
                    if bytes(b[pos:pos + 4]) != ZSTD_MAGIC:
                        break
                    end = _inflate(b, pos, _zstd().ZstdDecompressor(), sink)
                else:
                    if bytes(b[pos:pos + 6]) != b"\xfd7zXZ\x00":
                        break
                    end = _inflate(b, pos, lzma.LZMADecompressor(format=lzma.FORMAT_XZ), sink)
                if end is None:
                    if not sink.over:
                        broken = "Datenstrom endet vorzeitig (abgeschnitten?)"
                    break
                streams += 1
                pos = end
                while kind == "xz" and pos + 4 <= len(b) and bytes(b[pos:pos + 4]) == b"\x00\x00\x00\x00":
                    pos += 4  # Stream-Padding
        except (zlib.error, OSError, lzma.LZMAError, EOFError, ValueError, struct.error) as e:
            broken = f"nicht entpackbar: {e}"
        except Exception as e:  # noqa: BLE001 – ZstdError
            broken = f"nicht entpackbar: {e}"
        finally:
            sink.close()

        if streams > 1:
            r.add(G_PACKED, "Teile", f"{streams} aneinandergehängte Datenströme",
                  note="entsteht z. B. durch „cat a.gz b.gz“ oder paralleles Packen (pigz, pbzip2)")
            names = [h["name"] for h in headers[1:] if h.get("name") and h.get("name") != first.get("name")]
            if names:
                r.add(G_PACKED, "Weitere Originalnamen", ", ".join(names[:20]), risk=RISK_INFO, cat=CAT_PATH)
        if skipped:
            r.add(G_PACKED, "Zusatzblöcke", f"{skipped} „skippable frames“",
                  note="Zusatzdaten ohne Inhalt, z. B. Index oder Kennungen des Packprogramms")
        if pos < len(b) and not broken and not sink.over:
            rest = len(b) - pos
            if any(bytes(b[pos:pos + 4096])):
                r.add(G_PACKED, "Daten nach dem Ende", f"{fmt.size(rest)} ab 0x{pos:X}",
                      note="gehören nicht zum komprimierten Inhalt")
                r.warnings.append(f"{rest} Bytes nach dem Ende der komprimierten Daten")
        if broken and dict_id and not streams:
            broken = "nicht entpackbar ohne das passende Wörterbuch"
        if broken:
            r.add(G_PACKED, "Hinweis", broken)
        if sink.over:
            r.add(G_PACKED, "Nicht entpackt (Limit)", f"Inhalt größer als {fmt.size(cap)}")
        elif streams or sink.size:
            ratio = f" (Verhältnis {sink.size / f.size:.1f} : 1)" if f.size else ""
            r.add(G_PACKED, "Größe entpackt", fmt.size(sink.size) + ratio)
        if dst is not None:
            if sink.over or not sink.size:
                dst.unlink(missing_ok=True)
            else:
                ctx.extracted_total += sink.size
                r.children.append(EmbeddedItem(out_name, origin, sink.size, path=dst))
        elif sink.size and not sink.over:
            r.children.append(EmbeddedItem(out_name, origin, sink.size))
        return r

    @staticmethod
    def _gzip_fields(h: dict, r: AnalyzerResult) -> None:
        r.add(G_PACKED, "Format", "gzip (Deflate)")
        if h.get("name"):
            path_like = "/" in h["name"] or "\\" in h["name"]
            r.add(G_PACKED, "Originalname", h["name"], risk=RISK_WARN if path_like else RISK_INFO, cat=CAT_PATH,
                  note="Name der Datei, die gepackt wurde")
        when = _utc(h["mtime"])
        if when:
            r.add(G_PACKED, "Originalzeit", f"{_t(when)} UTC", risk=RISK_INFO, cat=CAT_TIME,
                  note="Änderungszeit der Originaldatei (oder Zeitpunkt des Packens, wenn aus einem Datenstrom)")
        else:
            r.add(G_PACKED, "Originalzeit", "nicht gespeichert",
                  note="z. B. „gzip -n“, Programmbibliotheken oder Webserver")
        r.add(G_PACKED, "Betriebssystem", _GZIP_OS.get(h["os"], f"Nr. {h['os']}"), risk=RISK_INFO, cat=CAT_SOFTWARE,
              note="vom Packprogramm eingetragen")
        level = {2: "höchste Stufe (-9)", 4: "schnellste Stufe (-1)"}.get(h["xfl"])
        if level:
            r.add(G_PACKED, "Kompression", level)
        if h.get("comment"):
            r.add(G_PACKED, "Kommentar", h["comment"][:2000], risk=RISK_WARN, cat=CAT_TEXT)
        if h.get("extra"):
            known = {"BC": "BGZF (Bioinformatik)", "RA": "Random Access", "AP": "Apollo"}
            r.add(G_PACKED, "Zusatzfeld", ", ".join(known.get(i, i) for i in h["extra"]))

    @staticmethod
    def _zstd_fields(b, r: AnalyzerResult) -> int:
        """Kopf des ersten echten Frames (führende „skippable frames“ übersprungen). Rückgabe: Wörterbuch-ID."""
        pos = 0
        for _ in range(100):
            skip = _zstd_skippable(b, pos)
            if skip is None:
                break
            pos += skip
        parts = ["Zstandard (zstd)"]
        if len(b) > pos + 4 and b[pos + 4] & 4:
            parts.append("mit Prüfsumme")
        r.add(G_PACKED, "Format", ", ".join(parts))
        try:
            info = _zstd().get_frame_info(bytes(b[pos:pos + 18]))
        except (_zstd().ZstdError, ValueError):  # beschädigter Kopf: das Entpacken danach meldet es
            return 0
        if info.dictionary_id:
            r.add(G_PACKED, "Wörterbuch-ID", str(info.dictionary_id), risk=RISK_INFO, cat=CAT_LINK_ID,
                  note="mit einem eigenen Wörterbuch gepackt; die Nummer verweist auf das Programm, das es mitbringt")
        return info.dictionary_id

    @staticmethod
    def _child_name(f: FileInput, h: dict) -> tuple[str, str]:
        if h.get("name"):
            name = h["name"].replace("\\", "/").rsplit("/", 1)[-1] or "inhalt"
            return name, ORIGIN_GZIP_NAME + " (Name aus dem gzip-Kopf)"
        base = os.path.basename(f.display_name)
        stem, ext = os.path.splitext(base)
        if ext.lower() in _TAR_SUFFIX:
            name = stem + _TAR_SUFFIX[ext.lower()]
        elif ext.lower() in (".gz", ".bz2", ".xz", ".z", ".zst") and stem:
            name = stem
        else:
            # keine Endung erfinden, sonst meldet der Bericht, dass sie nicht zum Inhalt passt
            name = (stem or base) + {".svgz": ".svg", ".emz": ".emf", ".wmz": ".wmf"}.get(ext.lower(), "")
        return name, f"{ORIGIN_UNPACKED} ({f.kind.kind})"
