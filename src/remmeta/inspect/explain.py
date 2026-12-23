"""Kurze Erklärungen zu häufigen Metadaten-Feldern (für die Zeile unter dem Wert).

Nur Felder, bei denen der Name allein nicht reicht. Gelb markierte Felder ohne eigene Erklärung bekommen den
Grund der Markierung (``sensitive.CAT_NOTE``).
"""

from __future__ import annotations

from .model import RISK_WARN
from .sensitive import CAT_NOTE

# Schlüssel: Tag-Name klein geschrieben, ohne Unterstriche (ExifTool, MediaInfo und ffprobe gemeinsam)
_EXPLAIN: dict[str, str] = {
    # Personen und Rechte
    "artist": "Fotograf oder Urheber, meist in der Kamera oder im Programm voreingestellt",
    "author": "Verfasser, oft automatisch aus dem Benutzerkonto übernommen",
    "xpauthor": "Verfasser, in Windows unter Eigenschaften → Details eingetragen",
    "creator": "Urheber",
    "copyright": "Urheberrechtsvermerk, meist mit Namen",
    "rights": "Urheberrechtsvermerk, meist mit Namen",
    "ownername": "in der Kamera eingetragener Besitzer",
    "cameraownername": "in der Kamera eingetragener Besitzer",
    "lastmodifiedby": "Benutzerkonto, das zuletzt gespeichert hat",
    "company": "Firma aus den Einstellungen des Programms",
    "manager": "Vorgesetzter aus den Dokumenteigenschaften",
    "captionwriter": "Person, die die Beschreibung geschrieben hat",
    "credit": "Bildnachweis",
    # Beschreibung
    "imagedescription": "Bildbeschreibung; manche Kameras schreiben hier nur einen Platzhalter",
    "usercomment": "Kommentar, z. B. von der Kamera, einer App oder von Hand",
    "xpcomment": "Kommentar aus Windows (Eigenschaften → Details)",
    "comment": "Kommentar, z. B. von einem Programm oder von Hand",
    "keywords": "Schlagwörter",
    "xpkeywords": "Schlagwörter aus Windows (Eigenschaften → Details)",
    "subject": "Betreff oder Schlagwörter",
    "rating": "Bewertung in Sternen",
    "ratingpercent": "Bewertung in Prozent",
    # Kamera und Gerät
    "make": "Hersteller des Geräts",
    "model": "Modell des Geräts",
    "lensmodel": "Objektiv",
    "lensmake": "Hersteller des Objektivs",
    "lensinfo": "Brennweiten- und Blendenbereich des Objektivs",
    "serialnumber": "Seriennummer: eindeutig für dieses eine Gerät",
    "internalserialnumber": "interne Seriennummer: eindeutig für dieses eine Gerät",
    "lensserialnumber": "Seriennummer des Objektivs",
    "bodyserialnumber": "Seriennummer der Kamera",
    "imageuniqueid": "eindeutige Kennung, die das Gerät für dieses Bild vergeben hat",
    "hostcomputer": "Modellname des Geräts, auf dem die Datei entstand",
    "exposuretime": "Belichtungszeit",
    "fnumber": "Blende",
    "iso": "Lichtempfindlichkeit",
    "focallength": "Brennweite",
    "focallengthin35mmformat": "Brennweite umgerechnet auf Kleinbild",
    "flash": "ob der Blitz ausgelöst hat",
    "whitebalance": "Weißabgleich",
    "meteringmode": "Belichtungsmessung",
    "exposureprogram": "Belichtungsprogramm",
    "exposurecompensation": "Belichtungskorrektur",
    "makernotes": "herstellereigene Daten, oft mit Seriennummer und Einstellungen",
    "makernoteversion": "Version der herstellereigenen Daten",
    "androidversion": "Android-Version des Telefons",
    "androidmodel": "Modell des Telefons",
    "androidmanufacturer": "Hersteller des Telefons",
    # Zeit
    "datetimeoriginal": "Zeitpunkt der Aufnahme laut Geräteuhr",
    "createdate": "Zeitpunkt, an dem die Datei erzeugt wurde (meist gleich der Aufnahme)",
    "modifydate": "Zeitpunkt der letzten Änderung laut Programm",
    "metadatadate": "Zeitpunkt, an dem die Metadaten zuletzt geändert wurden",
    "offsettime": "Zeitzone zu „ModifyDate“",
    "offsettimeoriginal": "Zeitzone der Aufnahme",
    "offsettimedigitized": "Zeitzone zu „CreateDate“",
    "subsectimeoriginal": "Sekundenbruchteile der Aufnahmezeit",
    "mediacreatedate": "Erstellzeit der Mediendaten (in UTC gespeichert)",
    "trackcreatedate": "Erstellzeit der Spur (in UTC gespeichert)",
    "creationtime": "Erstellzeit (in UTC gespeichert)",
    "encodeddate": "Zeitpunkt der Kodierung (in UTC)",
    "taggeddate": "Zeitpunkt, an dem die Angaben geschrieben wurden (in UTC)",
    "gpsdatetime": "Weltzeit vom Satelliten, unabhängig von der Geräteuhr",
    # Ort
    "gpslatitude": "geografische Breite",
    "gpslongitude": "geografische Länge",
    "gpsposition": "Breite und Länge zusammen",
    "gpsaltitude": "Höhe über dem Meeresspiegel",
    "gpsimgdirection": "Blickrichtung der Kamera",
    "gpscoordinates": "Breite, Länge und Höhe",
    "location": "Standort der Aufnahme",
    "city": "Stadt",
    "country": "Land",
    "sublocation": "Ortsteil oder genauer Ort",
    "gpsversionid": "Version des GPS-Formats, verrät keinen Ort",
    # Software und Herkunft
    "software": "Programm oder Firmware, mit der die Datei erstellt oder zuletzt gespeichert wurde",
    "creatortool": "Programm, mit dem die Datei erstellt wurde",
    "producer": "Programm, das die Datei erzeugt hat",
    "historysoftwareagent": "Programme, mit denen die Datei bearbeitet wurde",
    "historyaction": "Bearbeitungsschritte",
    "historywhen": "Zeitpunkte der Bearbeitungsschritte",
    "historyinstanceid": "Kennungen der einzelnen Bearbeitungsstände",
    "documentid": "Kennung des Dokuments: bleibt über Bearbeitungen und Kopien hinweg gleich",
    "originaldocumentid": "Kennung des ursprünglichen Dokuments: verknüpft alle Fassungen",
    "instanceid": "Kennung dieses Bearbeitungsstands",
    "derivedfromdocumentid": "Kennung der Datei, aus der diese entstanden ist",
    "derivedfrominstanceid": "Kennung des Bearbeitungsstands, aus dem diese Datei entstand",
    "xmptoolkit": "Programmbibliothek, die die XMP-Daten geschrieben hat",
    "encoder": "Programm oder Bibliothek, mit der kodiert wurde",
    "encodedlibrary": "Programmbibliothek, mit der kodiert wurde",
    "encodedlibraryname": "Programmbibliothek, mit der kodiert wurde",
    "writingapplication": "Programm, das die Datei geschrieben hat",
    "writinglibrary": "Programmbibliothek, die die Datei geschrieben hat",
    "encodingsettings": "Einstellungen beim Kodieren",
    "handlervendorid": "Hersteller des Programms, das die Spur geschrieben hat",
    "compressorname": "Name des Kodierers",
    "majorbrand": "Unterart des Formats; verrät manchmal das Gerät (z. B. „qt“ = Apple)",
    "compatiblebrands": "Unterarten, die die Datei auch erfüllt",
    # Bild
    "orientation": "wie das Bild gedreht angezeigt werden soll",
    "colorspace": "Farbraum",
    "profiledescription": "Name des Farbprofils",
    "xresolution": "Auflösung waagerecht (nur Angabe für den Druck)",
    "yresolution": "Auflösung senkrecht (nur Angabe für den Druck)",
    "resolutionunit": "Einheit der Auflösung",
    "ycbcrsubsampling": "Farbunterabtastung beim Speichern",
    "thumbnailimage": "kleines Vorschaubild; kann einen älteren Bildstand zeigen",
    "previewimage": "Vorschaubild; kann einen älteren Bildstand zeigen",
    "exifversion": "Version des EXIF-Formats",
    # Datei
    "filetype": "Dateityp laut Inhalt",
    "mimetype": "Internet-Medientyp",
    "exifbyteorder": "Byte-Reihenfolge der EXIF-Daten",
}


def explain(tag: str, cat: str = "", risk: str = "") -> str:
    """Erklärung für ein Feld; bei gelb markierten Feldern ohne eigene Erklärung der Grund der Markierung."""
    text = _EXPLAIN.get(tag.lower().replace("_", "").replace("-", ""), "")
    if not text and risk == RISK_WARN:
        text = CAT_NOTE.get(cat, "")
    return text
