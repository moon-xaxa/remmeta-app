"""ICC-Farbprofil eines bestimmten Bildschirms (z. B. in Bildschirmfotos vom Mac).

Standardprofile (sRGB, Display P3) verraten nichts. Ein vom System für den angeschlossenen Bildschirm erzeugtes
Profil enthält dagegen den Apple-Block ``mmod`` mit Hersteller, Modell und Seriennummer des Bildschirms sowie
``vcgt``/``ndin`` (Grafikkarten-Gamma, native Bildschirmdaten). ExifTool zeigt ``mmod`` nur als Binärdaten.
"""

from __future__ import annotations

import struct
import warnings

from ..base import Context, FileInput, pil_errors
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from ..sensitive import CAT_DEVICE, CAT_DEVICE_ID

GROUP = "Bildschirmprofil (ICC)"
_FAMILIES = {"image", "raw"}
# Hersteller-Kürzel aus EDID (PNP-ID), nur die häufigsten
_PNP = {"APP": "Apple", "DEL": "Dell", "SAM": "Samsung", "SDC": "Samsung Display", "GSM": "LG", "LGD": "LG Display",
        "AUO": "AU Optronics", "BOE": "BOE", "SHP": "Sharp", "LEN": "Lenovo", "HWP": "HP", "ACR": "Acer",
        "AUS": "Asus", "BNQ": "BenQ", "CMN": "Innolux", "EIZ": "Eizo", "NEC": "NEC", "PHL": "Philips"}


def icc_tags(icc: bytes) -> dict[bytes, bytes]:
    """Tag-Signatur → Rohdaten (ohne Prüfung der Typen)."""
    out: dict[bytes, bytes] = {}
    if len(icc) < 132 or icc[36:40] != b"acsp":
        return out
    count = min(struct.unpack(">I", icc[128:132])[0], 200)
    for i in range(count):
        pos = 132 + 12 * i
        if pos + 12 > len(icc):
            break
        sig, off, ln = struct.unpack(">4sII", icc[pos:pos + 12])
        if off + ln <= len(icc):
            out[sig] = icc[off:off + ln]
    return out


def pnp_id(v: int) -> str:
    """EDID-Herstellerkennung (3 Buchstaben zu je 5 Bit)."""
    letters = [(v >> 10) & 31, (v >> 5) & 31, v & 31]
    return "".join(chr(64 + x) for x in letters) if all(1 <= x <= 26 for x in letters) else f"0x{v:04X}"


def _read_icc(f: FileInput) -> bytes:
    from PIL import Image

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with Image.open(f.path) as im:  # liest nur den Kopf, dekodiert keine Bilddaten
            return im.info.get("icc_profile") or b""


class IccDisplay:
    name = "Bildschirmprofil"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.family in _FAMILIES and f.kind.kind != "svg" and 0 < f.size <= 512 * 1024 * 1024

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        try:
            icc = _read_icc(f)
        except pil_errors():  # Pillow kennt das Format nicht oder Datei beschädigt; das Profil zeigt auch ExifTool
            return r
        tags = icc_tags(icc)
        mmod = tags.get(b"mmod", b"")
        display = icc[12:16] == b"mntr" and (b"vcgt" in tags or b"ndin" in tags)
        if len(mmod) < 24 and not display:
            return r
        r.add(GROUP, "Art", "Farbprofil eines bestimmten Bildschirms",
              note="entsteht z. B. bei Bildschirmfotos am Mac: zeigt, an welchem Bildschirm das Bild gespeichert wurde")
        if len(mmod) >= 24:
            maker, model, serial, date = struct.unpack(">IIII", mmod[8:24])
            if maker:
                code = pnp_id(maker)
                r.add(GROUP, "Bildschirm-Hersteller", f"{code} ({_PNP[code]})" if code in _PNP else code,
                      risk=RISK_INFO, cat=CAT_DEVICE)
            if model:
                r.add(GROUP, "Bildschirm-Modell", f"0x{model:04X}", risk=RISK_INFO, cat=CAT_DEVICE,
                      note="Produktcode des Bildschirms laut EDID")
            if serial:
                r.add(GROUP, "Bildschirm-Seriennummer", str(serial), risk=RISK_WARN, cat=CAT_DEVICE_ID,
                      note="laut Profil (Apple-Block „mmod“): verbindet alle Bildschirmfotos dieses Bildschirms")
            if date:
                r.add(GROUP, "Herstellungsangabe (roh)", f"0x{date:08X}")
        if b"vcgt" in tags:
            r.add(GROUP, "Grafikkarten-Gamma (vcgt)", "vorhanden", note="Kalibrierung des Bildschirms")
        if b"ndin" in tags:
            r.add(GROUP, "Native Bildschirmdaten (ndin)", "vorhanden", note="Farbwerte des Bildschirms laut Hersteller")
        return r
