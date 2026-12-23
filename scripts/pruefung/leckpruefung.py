"""Unabhängige Leckprüfung über einen Bericht von ``remmeta clean --report``.

Verlässt sich nicht auf die Nachkontrolle von remmeta. Je bereinigter Datei:

1. **Bytesuche:** Werte persönlicher Felder aus dem Original („before“: Gerät, Seriennummer, Ort, Namen, Zeiten,
   Kennungen …) werden als UTF-8 und UTF-16 in den Bytes der Kopie gesucht.
2. **Feldprüfung:** Felder mit Personenbezug, die ExifTool in der Kopie noch findet („after“), werden gezählt,
   egal ob die Nachkontrolle sie als harmlos einstuft.

Aufruf: ``python scripts/pruefung/leckpruefung.py BERICHT.json [...] [--max 40]``. Ausgabe: Zusammenfassung nach Feldname und
die Fundstellen je Datei. Die Werte selbst werden nur gekürzt gezeigt.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

# Feldnamen (Teil nach dem Doppelpunkt) mit Personenbezug.
SENSIBEL = re.compile(
    r"GPS|Serial|Owner|Artist|Author|Creator(?!Tool)|By-?line|Copyright|^Make$|^Model$|HostComputer|Software|"
    r"Lens(Make|Model|ID)|Date|Comment|Description|Title|Keywords|^Subject$|Location|City|Country|^State$|"
    r"Sublocation|Address|UUID|UniqueID|DocumentID|InstanceID|ContentIdentifier|OwnerName|Person|RegionName|"
    r"History|Encoder|Encoded|Writer|Producer|Publisher|Composer|Album|Lyrics|Contact|Email|Phone|URL|Rights|"
    r"DeviceName|PhoneModel|AndroidVersion|Firmware|InternalSerial|LensInfo|Camera",
    re.I,
)
# Gruppen, die beim Bereinigen gewollt bleiben (Farbprofil-Kopf, Datei-Systemangaben von ExifTool selbst).
GRUPPE_HARMLOS = re.compile(r"^(ICC|ICC-header|ICC_Profile|ICC-meas|ICC-view|System|File|ExifTool|Composite)", re.I)
FELD_HARMLOS = re.compile(r"ProfileDateTime|ProfileCopyright|ProfileDescription|DeviceModelDesc|CMMType", re.I)
# Nur in der Feldprüfung, nicht in der Bytesuche: Herstellernamen stehen auch im Copyright allgemeiner Farbprofile
# („Copyright (c) 2016 Google Inc.“) und wären dort ein Fehlalarm.
NUR_FELD = re.compile(r"^(Lens)?Make$", re.I)
NULLWERT = re.compile(r"^[\s0:.\-+T/]*$|^(n/a|none|unknown|undef|null|0000:00:00 00:00:00)$", re.I)


def _werte(before: dict) -> dict[str, str]:
    out = {}
    for k, v in before.items():
        if not isinstance(v, str):
            v = str(v)
        gruppe, _, feld = k.partition(":")
        if GRUPPE_HARMLOS.match(gruppe) or FELD_HARMLOS.search(feld) or not SENSIBEL.search(feld):
            continue
        if NUR_FELD.match(feld):
            continue
        v = v.strip()
        if len(v) < 6 or NULLWERT.match(v) or v.startswith("(Binary data"):
            continue
        out[k] = v
    return out


def _varianten(v: str) -> list[bytes]:
    vs = {v}
    # ExifTool zeigt EXIF-Zeiten als „JJJJ:MM:TT hh:mm:ss“, XMP/ISO schreibt „JJJJ-MM-TTThh:mm:ss“.
    m = re.match(r"^(\d{4}):(\d\d):(\d\d) (\d\d:\d\d:\d\d)", v)
    if m:
        vs.add(m.group(0))
        vs.add(f"{m.group(1)}-{m.group(2)}-{m.group(3)}T{m.group(4)}")
    out = []
    for s in vs:
        out.append(s.encode("utf-8"))
        out.append(s.encode("utf-16-le"))
        out.append(s.encode("utf-16-be"))
    return out


def pruefe(bericht: Path) -> tuple[list, Counter, Counter, int]:
    eintraege = json.loads(bericht.read_text(encoding="utf-8"))
    funde = []
    byte_zaehler: Counter = Counter()
    feld_zaehler: Counter = Counter()
    geprueft = 0
    for e in eintraege:
        ausgabe = e.get("output")
        if not ausgabe or e.get("status") in ("fehler", "nicht_unterstuetzt"):
            continue
        p = Path(ausgabe)
        if not p.is_file():
            continue
        geprueft += 1
        try:
            daten = p.read_bytes()
        except OSError as exc:
            funde.append((e["source"], "lesefehler", str(exc), ""))
            continue
        for k, v in _werte(e.get("before") or {}).items():
            if any(b in daten for b in _varianten(v)):
                byte_zaehler[k.split(":", 1)[-1]] += 1
                funde.append((e["source"], "bytes", k, v))
        for k, v in (e.get("after") or {}).items():
            gruppe, _, feld = k.partition(":")
            if GRUPPE_HARMLOS.match(gruppe) or FELD_HARMLOS.search(feld) or not SENSIBEL.search(feld):
                continue
            if NULLWERT.match(str(v).strip()):
                continue
            feld_zaehler[k] += 1
            funde.append((e["source"], "feld", k, str(v)))
    return funde, byte_zaehler, feld_zaehler, geprueft


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("berichte", nargs="+", type=Path)
    ap.add_argument("--max", type=int, default=40, help="höchstens so viele Fundstellen je Art zeigen")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    for b in a.berichte:
        funde, bz, fz, n = pruefe(b)
        print(f"=== {b.name}: {n} Kopien geprüft, {sum(bz.values())} Byte-Funde, {sum(fz.values())} Feld-Funde")
        if bz:
            print("  Byte-Funde nach Feld:", ", ".join(f"{k} {c}" for k, c in bz.most_common()))
        if fz:
            print("  Feld-Funde:", ", ".join(f"{k} {c}" for k, c in fz.most_common()))
        je_art: dict[str, int] = defaultdict(int)
        for quelle, art, k, v in funde:
            je_art[art] += 1
            if je_art[art] <= a.max:
                print(f"  [{art}] {Path(quelle).name}: {k} = {v[:60]!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
