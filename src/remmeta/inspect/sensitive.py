"""Welche Metadaten-Felder verraten etwas über Person, Ort oder Gerät?

Einstufung warn/info für Zusammenfassung, Zählungen, Warnungen und den Filter „Nur Auffälliges“ beim Anzeigen
(keine Hervorhebung in der Oberfläche). Die Nachkontrolle beim Bereinigen hat eine eigene Liste (``core/residual.py``).
"""

from __future__ import annotations

import re

from .model import RISK_INFO, RISK_WARN

# Interne Kategorien (Field.cat): steuern Zusammenfassung und Einteilung, werden nicht angezeigt
CAT_PLACE = "Standort"
CAT_DEVICE_ID = "Geräte-Kennung"
CAT_PERSON = "Person"  # Name einer Person, Firma oder eines Kontos
CAT_TEXT = "Text"  # frei eingetragener Text: Titel, Kommentar, Beschreibung, Schlagwörter
CAT_DEVICE = "Gerät"
CAT_SOFTWARE = "Software"
CAT_TIME = "Zeitpunkt"
CAT_LINK_ID = "Kennung"  # verknüpft Bearbeitungsstände oder zusammengehörige Dateien
CAT_IMAGE = "Eingebettetes Bild"
CAT_PROMPT = "KI-Prompt"
CAT_PATH = "Pfad"  # Pfad oder Dateiname vom Rechner des Erstellers
CAT_SECRET = "Geheimnis"  # Passwort, API-Schlüssel, Token, privater Schlüssel
CAT_HIDDEN = "Versteckt"  # steht in der Datei, ist beim Ansehen aber unsichtbar (ausgeblendet, gelöscht, geschwärzt)

# Erklärung für als heikel (warn) eingestufte Felder, wenn es keine genauere gibt (Standort ist selbsterklärend)
CAT_NOTE = {
    CAT_DEVICE_ID: "eindeutig für dieses eine Gerät: verbindet alle Dateien, die damit entstanden sind",
    CAT_PERSON: "Name einer Person, einer Firma oder eines Kontos",
    CAT_TEXT: "frei eingetragener Text, kann Namen, Orte oder Persönliches enthalten",
    CAT_PATH: "Pfad vom Rechner des Erstellers, oft mit Benutzername",
    CAT_SECRET: "mögliches Passwort oder mögliche Zugangsdaten (Wert gekürzt)",
    CAT_HIDDEN: "beim Ansehen unsichtbar, steht aber in der Datei",
}

# (Muster auf den Tag-Namen, Risiko, Kategorie, Warntext oder "")
_RULES: list[tuple[re.Pattern[str], str, str, str]] = [
    (re.compile(r"^GPS(?!Version)|GPSPosition|GPSCoordinates|^Location|LocationName|ISO6709|^City$|^Sub-?location|"
                r"^Country|^State$|^Province|^Coordinates|com\.apple\.quicktime\.location", re.I),
     RISK_WARN, CAT_PLACE, "Standortangaben (GPS/Ort) vorhanden"),
    (re.compile(r"Serial|SerialNumber|BodySerial|LensSerial|InternalSerial|CameraSerial|UniqueCameraModel|"
                r"ImageUniqueID|DeviceID|HostComputer|^IMEI|OriginatorReference|BWF_UMID", re.I),
     RISK_WARN, CAT_DEVICE_ID, "Seriennummer oder Geräte-Kennung vorhanden"),
    (re.compile(r"^(Artist|Author|Authors|Creator|By-?line|Byline|OwnerName|CameraOwnerName|Owner|Copyright|"
                r"CopyrightNotice|Rights|Credit|Contact|LastModifiedBy|LastSavedBy|Company|Manager|Publisher|"
                r"Contributor|Writer-?Editor|CaptionWriter|Photographer|Composer|Performer|Initials|UserName|"
                r"XPAuthor|Lyricist|Conductor|Encoded-?By|Originator|Producer|Director|AppleID|PurchaseAccount|"
                r"AppleStoreAccount|AuthorName|AuthorIdentifier|CreatorName|OwnerID|PurchaserName|AccountName|"
                r"Email|Phone|Address|URL|WebStatement|Initial-?Creator|Printed-?By|Typist|Editor)$", re.I),
     RISK_WARN, CAT_PERSON, "Namen, Kommentare oder Beschreibungen vorhanden"),
    (re.compile(r"^(UserComment|XPComment|Comment|Description|ImageDescription|Caption-?Abstract|Title|Subject|"
                r"Keywords|XPKeywords|XPSubject|XPTitle|Instructions|Source)$", re.I),
     RISK_WARN, CAT_TEXT, "Namen, Kommentare oder Beschreibungen vorhanden"),
    (re.compile(r"Make$|Model$|LensModel|LensMake|LensID|LensInfo|CameraModelName|DeviceManufacturer|DeviceModel|"
                r"com\.apple\.quicktime\.(make|model)", re.I),
     RISK_INFO, CAT_DEVICE, ""),
    (re.compile(r"Software|CreatorTool|Producer|Application|AppVersion|HistorySoftwareAgent|Encoder|Writer|"
                r"ProcessingSoftware|Generator|Vendor$|com\.apple\.quicktime\.software", re.I),
     RISK_INFO, CAT_SOFTWARE, ""),
    (re.compile(r"Date|(?<!Exposure)(?<!Exposure_)Time(?!Scale|Zone|_?[Cc]ode|ToSample)|Created|Modified|Digitized|When$",
                re.I),
     RISK_INFO, CAT_TIME, ""),
    (re.compile(r"DocumentID|InstanceID|OriginalDocumentID|DerivedFrom|History|ContentIdentifier|"
                r"MediaGroupUUID|BurstUUID|ImageUniqueID|LivePhoto", re.I),
     RISK_INFO, CAT_LINK_ID, ""),
    (re.compile(r"ThumbnailImage|PreviewImage|JpgFromRaw|OtherImage|CoverArt|^Picture$|EmbeddedImage", re.I),
     RISK_INFO, CAT_IMAGE, ""),
]

# Gruppen, die nur Technik beschreiben (Dateisystem kommt aus eigener Analyse)
TECHNICAL_GROUPS = {"File", "Composite", "ExifTool", "System"}


def classify(group: str, tag: str) -> tuple[str, str, str]:
    """(Risiko, Kategorie, Warntext) für ein ExifTool-Feld ``Gruppe:Tag``."""
    if group in ("System",):
        return "", "", ""
    if tag.startswith("CoreProperties"):  # Office-Eigenschaften mit ungewöhnlichem Namensraum (ExifTool-Ersatzname)
        tag = tag[len("CoreProperties"):]
    if group == "PDF" and tag in ("Creator", "Producer"):
        # im PDF-Infobereich das Programm des Originals (z. B. Word) bzw. der PDF-Erzeuger, keine Person
        return RISK_INFO, CAT_SOFTWARE, ""
    if group == "CBOR" and tag == "Title":
        # C2PA: Name einer Ausgangsdatei (z. B. hochgeladenes Foto), kein Titel des Bildes
        return RISK_WARN, CAT_PATH, "Dateiname einer Ausgangsdatei gefunden"
    for pat, risk, cat, warning in _RULES:
        if pat.search(tag):
            # Technische Unterfelder (z. B. GPSVersionID) sind harmlos; Datum im File-Gruppe ist Dateisystem
            if group in TECHNICAL_GROUPS and risk != RISK_WARN:
                return "", "", ""
            return risk, cat, warning
    return "", "", ""
