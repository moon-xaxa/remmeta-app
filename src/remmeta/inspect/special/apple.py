"""Apple-Kennungen in Fotos und Videos (MakerNotes, QuickTime-Keys): verknüpfen Dateien und Geräte."""

from __future__ import annotations

from ..base import Context, FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from ..sensitive import CAT_DEVICE_ID, CAT_LINK_ID
from . import Tags

GROUP = "Apple-Kennungen"


# (Tag, Bezeichnung, Erklärung, Risiko)
_FIELDS = [
    ("ContentIdentifier", "Live-Photo-ID",
     "steht gleich im Foto und im zugehörigen kurzen Video – verknüpft beide Dateien", RISK_INFO),
    ("MediaGroupUUID", "Aufnahme-Gruppe", "verbindet Fotos/Videos desselben Moments (z. B. Live Photo, Serie)", RISK_INFO),
    ("BurstUUID", "Serienbild-ID", "alle Bilder derselben Serienaufnahme haben dieselbe ID", RISK_INFO),
    ("PhotoIdentifier", "Foto-ID", "eindeutige Kennung aus der Fotos-App", RISK_INFO),
    ("RunTimeSincePowerUp", "Gerät eingeschaltet seit",
     "Zeit seit dem letzten Neustart; Aufnahmen mit passender Laufzeit stammen vom selben Gerät", RISK_INFO),
    ("ImageCaptureType", "Aufnahmeart", "z. B. Porträt, Foto, Bildschirmfoto", ""),
    ("CameraType", "Kamera", "Haupt-, Weitwinkel-, Tele- oder Frontkamera", ""),
    ("LivePhotoAuto", "Live Photo automatisch", "", ""),
    ("LivePhotoVitalityScore", "Live-Photo-Bewertung", "", ""),
    ("SemanticStyle", "Fotografischer Stil", "", ""),
    ("AccelerationVector", "Lage des Geräts", "Neigung des Telefons bei der Aufnahme", ""),
    ("FocusDistanceRange", "Fokusbereich", "", ""),
    ("HDRHeadroom", "HDR-Spielraum", "", ""),
    ("LocationAccuracyHorizontal", "Standort-Genauigkeit", "in Metern", RISK_INFO),
    ("HostComputer", "Gerät (Modell)", "Modellname des Geräts, auf dem die Aufnahme entstand", RISK_WARN),
]


class AppleIds:
    name = "Apple-Kennungen"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return bool(f.exif) and f.kind.family in ("image", "raw", "video", "audio")

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        t = Tags(f.exif)
        apple = "Apple" in t.groups() or str(t.get("Make", "")).lower().startswith("apple")
        if not apple and "ContentIdentifier" not in t:
            return r
        for tag, label, note, risk in _FIELDS:
            hit = t.with_group(tag)
            if hit is None:
                continue
            group, value = hit
            cat = CAT_DEVICE_ID if tag == "HostComputer" else (CAT_LINK_ID if risk == RISK_INFO else "")
            r.add(GROUP, label, value, key=f"{group}:{tag}", risk=risk, note=note, cat=cat)
        if "ContentIdentifier" in t:
            kind = "Video" if f.kind.family == "video" else "Foto"
            other = "Foto" if kind == "Video" else "Video"
            r.add(GROUP, "Bedeutung", f"Teil eines Live Photos: das zugehörige {other} hat dieselbe Live-Photo-ID",
                  risk=RISK_INFO, cat=CAT_LINK_ID)
        return r
