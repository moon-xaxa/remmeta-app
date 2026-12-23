"""Verknüpfungen: Windows-`.lnk` (über LnkParse3) und Internetverknüpfungen `.url`/`.website` (INI-Text).

Eine `.lnk` verrät viel über den Rechner, auf dem sie entstand: Zielpfad (oft mit Benutzername), Laufwerkstyp,
**Seriennummer und Name des Laufwerks** (z. B. eines USB-Sticks), Netzwerkfreigaben, den **Rechnernamen** und über
die Link-Tracking-Kennungen (UUID Version 1) die **MAC-Adresse** und einen Zeitpunkt. ExifTool zeigt die meisten
Felder roh; hier werden sie gedeutet und bewertet.
"""

from __future__ import annotations

import datetime as dt
import re
import struct
import uuid
import warnings
from typing import Any

from .. import fmt
from ..base import Context, FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult, EmbeddedItem
from ..sensitive import CAT_DEVICE_ID, CAT_LINK_ID, CAT_PATH, CAT_PERSON, CAT_SOFTWARE, CAT_TEXT, CAT_TIME
from .docutil import EMAIL_RE, add_path, user_of_path

G_LNK = "Verknüpfung (LNK)"
G_URL = "Internetverknüpfung (URL)"
MAX_LNK = 4 << 20
MAX_URL = 1 << 20

_DRIVES = {"DRIVE_UNKNOWN": "unbekannt", "DRIVE_NO_ROOT_DIR": "ohne Stammverzeichnis",
           "DRIVE_REMOVABLE": "Wechseldatenträger (USB-Stick, Speicherkarte)", "DRIVE_FIXED": "Festplatte",
           "DRIVE_REMOTE": "Netzlaufwerk", "DRIVE_CDROM": "CD/DVD", "DRIVE_RAMDISK": "RAM-Disk"}
_SHOW = {"SW_SHOWMAXIMIZED": "maximiert", "SW_SHOWMINNOACTIVE": "minimiert"}
_ATTRS = {"FILE_ATTRIBUTE_READONLY": "schreibgeschützt", "FILE_ATTRIBUTE_HIDDEN": "versteckt",
          "FILE_ATTRIBUTE_SYSTEM": "System", "FILE_ATTRIBUTE_DIRECTORY": "Ordner",
          "FILE_ATTRIBUTE_ARCHIVE": "Archiv", "FILE_ATTRIBUTE_COMPRESSED": "komprimiert",
          "FILE_ATTRIBUTE_ENCRYPTED": "verschlüsselt", "FILE_ATTRIBUTE_OFFLINE": "offline"}
_KNOWN_FOLDERS = {
    "FDD39AD0-238F-46AF-ADB4-6C85480369C7": "Dokumente", "374DE290-123F-4565-9164-39C4925E467B": "Downloads",
    "B4BFCC3A-DB2C-424C-B029-7FE99A87C641": "Desktop", "33E28130-4E1E-4676-835A-98395C3BC3BB": "Bilder",
    "18989B1D-99B5-455B-841C-AB7C74E4DDFC": "Videos", "4BD8D571-6D19-48D3-BE97-422220080E43": "Musik",
    "905E63B6-C1BF-494E-B29C-65B732D3D21A": "Programme", "7C5A40EF-A0FB-4BFC-874A-C0F2E0B9FA8E": "Programme (x86)",
    "A77F5D77-2E2B-44C3-A6A2-ABA601054A51": "Startmenü\\Programme", "625B53C3-AB48-4EC1-BA1F-A1EF4146FC19": "Startmenü",
    "5E6C858F-0E22-4760-9AFE-EA3317B67173": "Benutzerordner", "1777F761-68AD-4D8A-87BD-30B759FA33DD": "Favoriten",
    "AE50C081-EBD2-438A-8655-8A092E34987A": "Zuletzt verwendet", "F38BF404-1D43-42F2-9305-67DE0B28FC23": "Windows",
    "1AC14E77-02E7-4E5D-B744-2EB1AE5198B7": "System32", "3EB685DB-65F9-4CF6-A03A-E3EF65729F3D": "AppData\\Roaming",
    "F1B32785-6FBA-4FCF-9D55-7B8E7F157091": "AppData\\Local", "A4115719-D62E-491D-AA7C-E74B8BE3B067": "Startmenü (alle)",
    "F3CE0F7C-4901-4ACC-8648-D5D44B04EF8F": "Benutzerordner", "DFDF76A2-C82A-4D63-906A-5644AC457385": "Öffentlich",
    "C4AA340D-F20F-4863-AFEF-F87EF2E6BA25": "Öffentlicher Desktop", "A52BBA46-E9E1-435F-B3D9-28DAA648C0F6": "OneDrive",
    "62AB5D82-FDC1-4DC3-A9DD-070D1D495D97": "ProgramData", "B97D20BB-F46A-4C97-BA10-5E3608430854": "Autostart",
    "8983036C-27C0-404B-8F08-102D10DCFD74": "Senden an", "A520A1A4-1780-4FF6-BD18-167343C5AF16": "AppData\\LocalLow",
}
# Stammordner der Shell-Elemente nach CLSID (LnkParse3 kennt nicht alle und meldet dann „Unknown“)
_ROOT_GUIDS = {
    "20D04FE0-3AEA-1069-A2D8-08002B30309D": "Dieser PC", "F02C1A0D-BE21-4350-88B0-7367FC96EF3C": "Netzwerk",
    "208D2C60-3AEA-1069-A2D7-08002B30309D": "Netzwerk", "59031A47-3F72-44A7-89C5-5595FE6B30EE": "Benutzerordner",
    "450D8FBA-AD25-11D0-98A8-0800361B1103": "Dokumente", "645FF040-5081-101B-9F08-00AA002F954E": "Papierkorb",
    "871C5380-42A0-1069-A2EA-08002B30309D": "Internet", "21EC2020-3AEA-1069-A2DD-08002B30309D": "Systemsteuerung",
    "26EE0668-A00A-44D7-9371-BEB064C98683": "Systemsteuerung", "031E4825-7B94-4DC3-B131-E946B44C8DD5": "Bibliotheken",
    "018D5C66-4533-4307-9B53-224DE2ED1FE6": "OneDrive", "679F85CB-0220-4080-B29B-5540CC05AAB6": "Schnellzugriff",
    "F874310E-B6B7-47DC-BC84-B9E6B38F5903": "Start", "B4BFCC3A-DB2C-424C-B029-7FE99A87C641": "Desktop",
}
_VK_NAMES = {0x08: "Rücktaste", 0x09: "Tab", 0x0D: "Eingabe", 0x1B: "Esc", 0x20: "Leertaste", 0x21: "Bild auf",
             0x22: "Bild ab", 0x23: "Ende", 0x24: "Pos1", 0x2D: "Einfg", 0x2E: "Entf", 0x90: "Num", 0x91: "Rollen"}
# (Format-ID, Eigenschafts-ID) → Name; der Rest wird mit Format-ID angezeigt
_PROPS = {
    ("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3", 5): "App-Kennung (AppUserModel.ID)",
    ("446D16B1-8DAD-4870-A748-402EA43D788C", 104): "Konto-SID",
    ("46588AE2-4CBC-4338-BBFC-139326986DCE", 4): "Konto-SID",
    ("28636AA6-953D-11D2-B5D6-00C04FD918D0", 30): "Vollständiger Pfad",
    ("B725F130-47EF-101A-A5F1-02608C9EEBAC", 10): "Dateiname",
    ("B725F130-47EF-101A-A5F1-02608C9EEBAC", 4): "Dateityp",
    ("B725F130-47EF-101A-A5F1-02608C9EEBAC", 12): "Größe",
    ("B725F130-47EF-101A-A5F1-02608C9EEBAC", 14): "Geändert",
    ("B725F130-47EF-101A-A5F1-02608C9EEBAC", 15): "Erstellt",
    ("B725F130-47EF-101A-A5F1-02608C9EEBAC", 16): "Letzter Zugriff",
    ("DABD30ED-0043-4789-A7F8-D013A4736622", 100): "Ordner",
}
_ROOTS = {"My Computer": "Dieser PC", "Network": "Netzwerk", "Users Files": "Benutzerordner",
          "Internet Explorer": "Internet", "Control Panel": "Systemsteuerung", "Recycle Bin": "Papierkorb"}
_SID_RE = re.compile(r"\bS-1-5-21-\d+-\d+-\d+-\d+\b")
_SUSPICIOUS = re.compile(r"powershell|cmd(?:\.exe)?\s*/[ck]|mshta|wscript|cscript|rundll32|regsvr32|certutil|"
                         r"bitsadmin|-enc(?:odedcommand)?\b|frombase64|https?://", re.I)
_GAP_RE = re.compile(r"[ \t\r\n\u00a0]{20,}")
_UUID_EPOCH = 0x01B21DD213814000  # 15.10.1582 in 100-ns-Schritten vor 1970


def _t(d: Any) -> str:
    if not isinstance(d, dt.datetime):
        return str(d)
    if d.tzinfo:
        d = d.astimezone(dt.UTC)
    return f"{d:%Y-%m-%d %H:%M:%S} UTC"


def _valid_time(d: Any) -> bool:
    return isinstance(d, dt.datetime) and d.year > 1601


def uuid1_info(text: str) -> tuple[dt.datetime | None, str, bool] | None:
    """UUID Version 1 → (Zeitpunkt, MAC-Adresse, zufällig?). Andere Versionen → None."""
    try:
        u = uuid.UUID(str(text))
    except ValueError:
        return None
    if u.version != 1 or u.int == 0:
        return None
    try:
        when = dt.datetime.fromtimestamp((u.time - _UUID_EPOCH) / 1e7, dt.UTC)
    except (OverflowError, OSError, ValueError):
        when = None
    mac = ":".join(f"{(u.node >> s) & 0xFF:02X}" for s in range(40, -8, -8))
    return when, mac, bool((u.node >> 40) & 1)  # Multicast-Bit: kein echter Netzwerkadapter


def _path(r: AnalyzerResult, group: str, label: str, path: str, note: str = "", *, always: bool = False) -> None:
    """Pfad mit Benutzername (oder Hauptziel) gelb, sonst nur Info."""
    if always or user_of_path(path):
        add_path(r, group, label, path, note)
    else:
        r.add(group, label, path, risk=RISK_INFO, cat=CAT_PATH, note=note)


# --- LNK ---------------------------------------------------------------------------------------------------------

def _shell_path(items: list[dict], long_names: list[str | None] | None = None) -> str:
    """Ordnerkette; `long_names` (gleiche Reihenfolge wie die Elemente) ersetzt die 8.3-Kurznamen."""
    if long_names is not None and len(long_names) != len(items or []):
        long_names = None
    parts: list[str] = []
    for i, it in enumerate(items or []):
        cls = it.get("class", "")
        name = it.get("primary_name") or (it.get("file_entry") or {}).get("primary_name")
        if cls == "Root Folder":
            guid = str(it.get("guid") or "").upper()
            root = str(it.get("sort_index") or "")
            parts.append(_ROOT_GUIDS.get(guid) or _ROOTS.get(root) or (root if root and root != "Unknown" else guid)
                         or "Stamm")
        elif cls == "Volume Item":
            parts.append(str(it.get("volume_name") or "Laufwerk"))
        elif name:
            parts.append(str((long_names[i] if long_names else None) or name))
        elif it.get("location"):
            parts.append(str(it["location"]))
        elif cls == "Control panel CPL file" and not it.get("name"):
            continue  # LnkParse3 deutet manche Zwischenelemente (z. B. vor Netzwerkfreigaben) so; ohne Inhalt
        else:
            parts.append(f"[{cls or '?'}]")
    return " › ".join(parts)


def _ext_name(item: bytes) -> str | None:
    """Langer Name aus der Erweiterung 0xBEEF0004 eines Datei-/Ordner-Elements (LnkParse3 liest sie nicht)."""
    if len(item) < 0x20 or item[2] & 0x70 != 0x30:
        return None
    off = int.from_bytes(item[-2:], "little")
    if not 4 <= off <= len(item) - 10:
        return None
    ext = item[off:]
    size, ver, sig = struct.unpack_from("<HHI", ext)
    if sig != 0xBEEF0004 or size > len(ext) or ver < 3:
        return None
    pos = 18 + (18 if ver >= 7 else 0) + 2 + (4 if ver >= 9 else 0) + (4 if ver >= 8 else 0)
    raw = ext[pos:size]
    end = next((i for i in range(0, len(raw) - 1, 2) if raw[i:i + 2] == b"\0\0"), -1)
    if end <= 0:
        return None
    name = raw[:end].decode("utf-16-le", "replace")
    return name if name.isprintable() else None


def long_names(raw: bytes) -> list[str | None] | None:
    """Lange Namen je Element der LinkTargetIDList (None, wo keiner steht); None ohne Liste."""
    if len(raw) < 0x4E or not struct.unpack_from("<I", raw, 0x14)[0] & 0x01:
        return None
    end = 0x4E + struct.unpack_from("<H", raw, 0x4C)[0]
    pos, out = 0x4E, []
    while pos + 2 <= min(end, len(raw)):
        size = struct.unpack_from("<H", raw, pos)[0]
        if size == 0 or size < 3 or pos + size > end:
            break
        try:
            out.append(_ext_name(raw[pos:pos + size]))
        except struct.error:
            out.append(None)
        pos += size
    return out


def hotkey_text(raw: int) -> str:
    """HotKeyFlags: unteres Byte virtueller Tastencode, oberes Byte Umschalt (1), Strg (2), Alt (4)."""
    vk, mods = raw & 0xFF, raw >> 8
    if 0x30 <= vk <= 0x5A:
        key = chr(vk)
    elif 0x70 <= vk <= 0x87:
        key = f"F{vk - 0x6F}"
    else:
        key = _VK_NAMES.get(vk, f"Taste 0x{vk:02X}")
    names = [n for bit, n in ((2, "Strg"), (4, "Alt"), (1, "Umschalt")) if mods & bit]
    return "+".join([*names, key])


def _lnk_header(r: AnalyzerResult, h: dict) -> None:
    for key, label in (("creation_time", "Ziel erstellt"), ("modified_time", "Ziel geändert"),
                       ("accessed_time", "Ziel zuletzt geöffnet")):
        if _valid_time(h.get(key)):
            r.add(G_LNK, label, _t(h[key]), risk=RISK_INFO, cat=CAT_TIME,
                  note="Zeit der Zieldatei, als die Verknüpfung angelegt oder zuletzt aktualisiert wurde")
    if h.get("file_size"):
        r.add(G_LNK, "Größe des Ziels", fmt.size(int(h["file_size"])))
    attrs = [_ATTRS.get(a, a) for a in h.get("file_flags") or [] if a != "FILE_ATTRIBUTE_NORMAL"]
    if attrs:
        r.add(G_LNK, "Attribute des Ziels", ", ".join(attrs))
    if h.get("windowstyle") in _SHOW:
        r.add(G_LNK, "Fenster beim Start", _SHOW[h["windowstyle"]])
    if h.get("r_hotkey"):
        r.add(G_LNK, "Tastenkürzel", hotkey_text(int(h["r_hotkey"])))
    flags = h.get("link_flags") or []
    if "RunAsUser" in flags:
        r.add(G_LNK, "Ausführen als Administrator", "ja")


def _lnk_info(r: AnalyzerResult, info: dict) -> None:
    loc = info.get("location_info") or {}
    suffix = info.get("common_path_suffix_unicode") or info.get("common_path_suffix") or ""
    base = info.get("local_base_path_unicode") or info.get("local_base_path") or ""
    if base:
        target = base + (("" if base.endswith("\\") or not suffix else "\\") + suffix if suffix else "")
        _path(r, G_LNK, "Ziel", target, "Pfad der Datei, auf die die Verknüpfung zeigt", always=True)
    net = loc.get("net_name_unicode") or loc.get("net_name")
    if net:
        target = net + ("\\" + suffix if suffix else "")
        add_path(r, G_LNK, "Ziel im Netzwerk", target, "Freigabe auf einem anderen Rechner (Servername)")
        dev = loc.get("device_name_unicode") or loc.get("device_name")
        if dev:
            r.add(G_LNK, "Netzlaufwerk-Buchstabe", dev)
        if loc.get("network_provider_type"):
            r.add(G_LNK, "Netzwerk-Anbieter", str(loc["network_provider_type"]).removeprefix("WNNC_NET_"))
    if loc.get("drive_type"):
        r.add(G_LNK, "Laufwerkstyp", _DRIVES.get(loc["drive_type"], loc["drive_type"]), risk=RISK_INFO,
              cat=CAT_DEVICE_ID if loc["drive_type"] == "DRIVE_REMOVABLE" else "")
    serial = loc.get("drive_serial_number")
    if serial:
        try:
            n = int(str(serial), 16) if isinstance(serial, str) else int(serial)
            serial = f"{n >> 16:04X}-{n & 0xFFFF:04X}"
        except ValueError:
            pass
        r.add(G_LNK, "Laufwerks-Seriennummer", serial, risk=RISK_WARN, cat=CAT_DEVICE_ID,
              note="beim Formatieren vergeben; erkennt den Datenträger (z. B. einen bestimmten USB-Stick) wieder")
    label = loc.get("volume_label_unicode") or loc.get("volume_label")
    if label:
        r.add(G_LNK, "Laufwerksname", label, risk=RISK_WARN, cat=CAT_TEXT, note="frei gewählter Name des Laufwerks")


def _lnk_strings(r: AnalyzerResult, data: dict) -> None:
    if data.get("description"):
        r.add(G_LNK, "Kommentar", data["description"], risk=RISK_INFO, cat=CAT_TEXT)
    if data.get("relative_path"):
        r.add(G_LNK, "Relativer Pfad", data["relative_path"])
    if data.get("working_directory"):
        _path(r, G_LNK, "Arbeitsordner", data["working_directory"])
    args = data.get("command_line_arguments")
    if args:
        gaps = [len(m.group()) for m in _GAP_RE.finditer(args)]
        shown = _GAP_RE.sub(lambda m: f" [… {len(m.group())} Leerzeichen …] ", args.strip())
        notes = []
        if len(args) > 260:
            notes.append(f"{len(args)} Zeichen; im Eigenschaften-Fenster sieht man nur die ersten 260")
        if gaps:
            notes.append("lange Leerzeichen-Folgen verstecken den Rest des Befehls")
        r.add(G_LNK, "Argumente", shown[:2000], risk=RISK_INFO, note="; ".join(notes))
        if _SUSPICIOUS.search(args) or len(args) > 260 or gaps:
            r.warnings.append("Verknüpfung startet einen Befehl mit verdächtigen Argumenten (typisch für Schadsoftware)")
    if data.get("icon_location"):
        _path(r, G_LNK, "Symbol", data["icon_location"])


def _tracker(r: AnalyzerResult, t: dict) -> None:
    mid = t.get("machine_identifier")
    if mid:
        r.add(G_LNK, "Rechnername", mid, risk=RISK_WARN, cat=CAT_DEVICE_ID,
              note="NetBIOS-Name des Rechners, auf dem die Zieldatei lag (Link-Tracking)")
    seen: set[str] = set()
    for key, prefix in (("droid_file_identifier", ""), ("birth_droid_file_identifier", "Ursprüngliche ")):
        info = uuid1_info(t.get(key) or "")
        if not info:
            continue
        when, mac, random = info
        if mac not in seen:
            seen.add(mac)
            r.add(G_LNK, f"{prefix}MAC-Adresse", mac,
                  risk=RISK_INFO if random else RISK_WARN, cat=CAT_DEVICE_ID,
                  note="zufällige Kennung statt echter Netzwerkkarte" if random
                  else "Netzwerkkarte des Rechners, der die Datei-Kennung vergab (steckt in der UUID)")
        if when and key == "droid_file_identifier":
            r.add(G_LNK, "Zeitpunkt der Datei-Kennung", _t(when), risk=RISK_INFO, cat=CAT_TIME,
                  note="wann Windows der Zieldatei ihre Link-Tracking-Kennung gab")
    vol, bvol = t.get("droid_volume_identifier"), t.get("birth_droid_volume_identifier")
    fid, bfid = t.get("droid_file_identifier"), t.get("birth_droid_file_identifier")
    if vol:
        r.add(G_LNK, "Datenträger-Kennung", vol, risk=RISK_INFO, cat=CAT_LINK_ID,
              note="eindeutige Kennung des NTFS-Datenträgers (Link-Tracking)")
    if fid:
        r.add(G_LNK, "Datei-Kennung", fid, risk=RISK_INFO, cat=CAT_LINK_ID)
    if (bvol and bvol != vol) or (bfid and bfid != fid):
        r.add(G_LNK, "Ziel verschoben", "ja", risk=RISK_INFO,
              note="Kennungen bei der Entstehung und jetzt unterscheiden sich: Zieldatei wurde verschoben oder kopiert")


def _props(r: AnalyzerResult, block: dict) -> None:
    shown = 0
    for store in block.get("property_store") or []:
        fmtid = str(store.get("format_id") or "").upper()
        for v in store.get("serialized_property_values") or []:
            value = v.get("value")
            if value in (None, "", b"") or isinstance(value, (bytes, list, dict)) or shown >= 30:
                continue
            pid = v.get("id") if v.get("id") is not None else v.get("name")
            label = _PROPS.get((fmtid, pid)) or f"Eigenschaft {{{fmtid}}} {pid}"
            shown += 1
            if isinstance(value, dt.datetime):
                r.add(G_LNK, label, _t(value), risk=RISK_INFO, cat=CAT_TIME)
            elif isinstance(value, str) and _SID_RE.search(value):
                r.add(G_LNK, label, value, risk=RISK_WARN, cat=CAT_PERSON,
                      note="Sicherheitskennung (SID) des Windows-Benutzerkontos")
            elif isinstance(value, str) and re.match(r"(?:[A-Za-z]:\\|\\\\)", value):
                _path(r, G_LNK, label, value)
            else:
                r.add(G_LNK, label, value if isinstance(value, (int, float)) else str(value)[:1000])


def _extras(r: AnalyzerResult, extra: dict) -> None:
    if t := extra.get("DISTRIBUTED_LINK_TRACKER_BLOCK"):
        _tracker(r, t)
    if e := extra.get("ENVIRONMENTAL_VARIABLES_LOCATION_BLOCK"):
        p = e.get("target_unicode") or e.get("target_ansi")
        has_target = any(f.name in ("Ziel", "Ziel im Netzwerk") for f in r.groups.get(G_LNK, []))
        if p and "%" not in p and not has_target:
            # Ziel war beim Anlegen nicht erreichbar (z. B. Freigabe offline): Windows speichert es nur hier
            if p.startswith("\\\\"):
                add_path(r, G_LNK, "Ziel im Netzwerk", p, "Freigabe auf einem anderen Rechner (Servername)")
            else:
                _path(r, G_LNK, "Ziel", p, "Pfad der Datei, auf die die Verknüpfung zeigt", always=True)
        elif p:
            _path(r, G_LNK, "Ziel mit Umgebungsvariablen", p)
    if e := extra.get("ICON_LOCATION_BLOCK"):
        p = e.get("target_unicode") or e.get("target_ansi")
        if p:
            _path(r, G_LNK, "Symbol mit Umgebungsvariablen", p)
    if k := extra.get("KNOWN_FOLDER_LOCATION_BLOCK"):
        fid = str(k.get("known_folder_id") or "").upper()
        r.add(G_LNK, "Bekannter Ordner", _KNOWN_FOLDERS.get(fid, fid))
    if d := extra.get("DARWIN_BLOCK"):
        r.add(G_LNK, "Installiert mit (MSI)", d.get("darwin_data_unicode") or d.get("darwin_data_ansi") or "?",
              risk=RISK_INFO, cat=CAT_SOFTWARE, note="Windows-Installer-Verknüpfung (Produkt-/Komponentenkennung)")
    if s := extra.get("SHIM_LAYER_BLOCK"):
        r.add(G_LNK, "Kompatibilitätsmodus", s.get("layer_name") or "?")
    if "CONSOLE_PROPERTIES_BLOCK" in extra:
        r.add(G_LNK, "Konsolen-Einstellungen", "vorhanden (Schrift, Farben, Fenstergröße)")
    if m := extra.get("METADATA_PROPERTIES_BLOCK"):
        _props(r, m)
    unknown = extra.get("UNKNOWN_BLOCK")
    if unknown:
        r.add(G_LNK, "Unbekannte Zusatzblöcke", len(unknown))


class LnkDetails:
    name = "Verknüpfung (LNK)"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "lnk" and 0 < f.size <= MAX_LNK

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        import LnkParse3

        r = AnalyzerResult()
        raw = bytes(f.data)
        if len(raw) < 0x4C:
            r.add(G_LNK, "Hinweis", "Verknüpfung endet vorzeitig (abgeschnitten?): Kopf unvollständig")
            return r
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            try:
                lnk = LnkParse3.lnk_file(indata=raw)
                d = lnk.get_json(get_all=True)
            except Exception as e:  # noqa: BLE001 - beschädigte Verknüpfung: LnkParse3 wirft Verschiedenes
                r.add(G_LNK, "Hinweis", f"Verknüpfung nicht vollständig lesbar ({type(e).__name__})")
                return r
        for step in (lambda: _lnk_info(r, d.get("link_info") or {}), lambda: _lnk_strings(r, d.get("data") or {}),
                     lambda: _lnk_header(r, d.get("header") or {}), lambda: _extras(r, d.get("extra") or {})):
            try:
                step()
            except Exception as e:  # noqa: BLE001 - ein kaputter Teil soll die übrigen nicht verhindern
                r.add(G_LNK, "Hinweis", f"Teil nicht lesbar ({type(e).__name__}: {e})")
        items = (d.get("target") or {}).get("items") or []
        names = None
        if not items:  # Ordnerkette nur im Zusatzblock (z. B. Netzwerkziele)
            items = ((d.get("extra") or {}).get("SHELL_ITEM_IDENTIFIER_BLOCK") or {}).get("id_list") or []
        else:
            try:
                names = long_names(raw)
            except struct.error:
                names = None
        if items and (path := _shell_path(items, names)):
            r.add(G_LNK, "Ziel laut Shell-Elementen", path,
                  note="gespeicherte Ordnerkette" + ("" if names and any(names) else " (kurze 8.3-Namen möglich)"))
        # LnkParse3 zählt Daten hinter dem Endblock zur Verknüpfung (TERMINAL_BLOCK); das echte Ende liegt davor
        size = int(d.get("size") or 0) - sum(len(e.appended_data()) for e in lnk.extras
                                              if e.name() == "TERMINAL_BLOCK")
        if size > f.size or (size >= 4 and raw[size - 4:size] != b"\0\0\0\0"):
            r.add(G_LNK, "Hinweis", "Verknüpfung endet vorzeitig (abgeschnitten?): Endblock fehlt")
        elif 0 < size < f.size:
            r.add(G_LNK, "Daten nach dem Ende", fmt.size(f.size - size), risk=RISK_WARN,
                  note="hinter der Verknüpfung angehängt; so verstecken Schadprogramme ihre Nutzlast")
            r.children.append(EmbeddedItem(name="angehängt.bin", origin="LNK: Daten nach dem Ende",
                                           size=f.size - size, offset=size))
        if any(fl.name in ("Laufwerks-Seriennummer", "Rechnername", "MAC-Adresse") for fl in r.groups.get(G_LNK, [])):
            r.warnings.append("Verknüpfung verrät Laufwerk, Rechnername oder Netzwerkkarte des Erstellers")
        return r


# --- URL ---------------------------------------------------------------------------------------------------------

_URL_SECTION = re.compile(r"^\s*\[([^\]]+)\]\s*$")
# Eigenschaften (Format-ID, Nummer) der Internetverknüpfung laut Windows-SDK (intshcut.h)
_IS = "000214A0-0000-0000-C000-000000000046"  # PID_IS_*
_INTSITE = "000214A1-0000-0000-C000-000000000046"  # PID_INTSITE_*
_URL_PROPS = {(_IS, 2): "Adresse", (_IS, 4): "Name", (_IS, 5): "Arbeitsordner", (_IS, 9): "Symbol",
              (_IS, 11): "Autor", (_IS, 12): "Beschreibung", (_IS, 13): "Kommentar",
              (_INTSITE, 3): "Autor", (_INTSITE, 4): "Letzter Besuch", (_INTSITE, 5): "Zuletzt geändert",
              (_INTSITE, 6): "Anzahl Besuche", (_INTSITE, 7): "Beschreibung", (_INTSITE, 8): "Kommentar",
              (_INTSITE, 15): "Adresse", (_INTSITE, 16): "Titel", (_INTSITE, 18): "Codepage",
              (_INTSITE, 21): "Symbol",
              ("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3", 5): "App-Kennung (AppUserModel.ID)"}
_URL_TIMES = ("Letzter Besuch", "Zuletzt geändert")
_STR_TYPES = ("8", "30", "31")
_TEXT_PROPS = ("Autor", "Titel", "Name", "Adresse", "Symbol", "Arbeitsordner", "Beschreibung", "Kommentar")


def parse_ini(text: str) -> list[tuple[str, str, str]]:
    """(Abschnitt, Schlüssel, Wert) in Dateireihenfolge; doppelte Schlüssel bleiben erhalten."""
    out: list[tuple[str, str, str]] = []
    section = ""
    for line in text.splitlines():
        if (m := _URL_SECTION.match(line)) is not None:
            section = m.group(1).strip()
        elif "=" in line and not line.lstrip().startswith((";", "#")):
            k, _, v = line.partition("=")
            out.append((section, k.strip(), v.strip()))
    return out


def _decode_text(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", "replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", "replace")


def _url_time(value: str) -> str | None:
    """„Modified=“: FILETIME als 16 Hex-Zeichen (Little Endian), oft mit einem Byte dahinter."""
    h = value.strip()
    if not re.fullmatch(r"[0-9A-Fa-f]{16,18}", h):
        return None
    ft = int.from_bytes(bytes.fromhex(h[:16]), "little")
    try:
        return _t(dt.datetime(1601, 1, 1, tzinfo=dt.UTC) + dt.timedelta(microseconds=ft // 10)) if ft else None
    except OverflowError:
        return None


def _prop_time(value: str) -> str | None:
    """Zeitwert einer Eigenschaft: FILETIME als Hex-Bytes (wie „Modified=“) oder als Zahl (dezimal/0x…)."""
    if t := _url_time(value):
        return t
    try:
        ft = int(value.strip(), 0)
    except ValueError:
        return None
    if not 116444736000000000 <= ft < 159000000000000000:  # 1970 … 2104
        return None
    return _t(dt.datetime(1601, 1, 1, tzinfo=dt.UTC) + dt.timedelta(microseconds=ft // 10))


def _utf7(value: str) -> str:
    try:
        return value.encode("ascii").decode("utf-7")
    except (UnicodeError, ValueError):
        return value


def _url_value(r: AnalyzerResult, label: str, value: str) -> None:
    if value.lower().startswith("file:") or re.match(r"(?:[A-Za-z]:\\|\\\\)", value):
        _path(r, G_URL, label, value, always=label in ("Adresse", "Basisadresse"))
    elif EMAIL_RE.search(value):
        r.add(G_URL, label, value, risk=RISK_WARN, cat=CAT_PERSON, note="enthält eine E-Mail-Adresse")
    else:
        r.add(G_URL, label, value, risk=RISK_INFO, cat=CAT_TEXT if label != "Symbol" else "")


class UrlShortcut:
    name = "Internetverknüpfung (URL)"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "url_shortcut" and 0 < f.size <= MAX_URL

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        entries = parse_ini(_decode_text(bytes(f.data)))
        url = ""
        for section, key, value in entries:
            sec, k = section.lower(), key.lower()
            if not value:
                continue
            if sec in ("internetshortcut", "internetshortcut.a", "internetshortcut.w", "default"):
                if sec == "internetshortcut.w":
                    value = _utf7(value)
                if k == "url":
                    if value == url:
                        continue
                    _url_value(r, "Adresse" if not url else f"Adresse ({section})", value)
                    url = url or value
                elif k == "baseurl":
                    if value != url:
                        _url_value(r, "Basisadresse", value)
                elif k == "iconfile":
                    _url_value(r, "Symbol", value)
                elif k == "workingdirectory":
                    _path(r, G_URL, "Arbeitsordner", value)
                elif k == "modified":
                    t = _url_time(value)
                    r.add(G_URL, "Zuletzt geändert", t or value, risk=RISK_INFO, cat=CAT_TIME if t else "",
                          note="vom Browser bzw. Windows beim Speichern eingetragen" if t else "")
                elif k == "idlist":
                    r.add(G_URL, "Shell-Elementliste", "vorhanden")
                elif k in ("iconindex", "hotkey", "showcommand") and value in ("0", "1"):
                    continue
                elif k == "author":
                    r.add(G_URL, "Autor", value, risk=RISK_WARN, cat=CAT_PERSON)
                else:
                    r.add(G_URL, f"{key}", value[:1000])
            elif (m := re.fullmatch(r"\{?([0-9A-Fa-f-]{36})\}?", section)) and k.startswith("prop"):
                fmtid = m.group(1).upper()
                try:
                    pid = int(k[4:])
                except ValueError:
                    continue
                vtype, comma, val = value.partition(",")
                vtype = vtype.strip() if comma else ""
                val = val.strip() if comma else value  # „Prop12=2“: Wert ohne Typangabe
                label = _URL_PROPS.get((fmtid, pid)) or f"Eigenschaft {{{fmtid}}} {pid}"
                is_str = vtype in _STR_TYPES
                if (label in _URL_TIMES and is_str) or (label in _TEXT_PROPS and vtype and not is_str):
                    label = f"Eigenschaft {{{fmtid}}} {pid}"  # Typ passt nicht zum Namen laut intshcut.h
                if vtype == "64" or (label in _URL_TIMES and not is_str):
                    t = _prop_time(val)
                    r.add(G_URL, label, t or val, risk=RISK_INFO, cat=CAT_TIME if t else "")
                elif label == "Autor" and is_str:
                    r.add(G_URL, label, val, risk=RISK_WARN, cat=CAT_PERSON)
                elif is_str and label == "Arbeitsordner":
                    _path(r, G_URL, label, val)
                elif is_str:
                    _url_value(r, label, val)
                else:
                    r.add(G_URL, label, val)
            else:
                r.add(G_URL, f"[{section}] {key}", value[:1000])
        if not r.groups:
            r.add(G_URL, "Hinweis", "keine Einträge gefunden")
        return r
