"""Einteilung der Felder nach Bedeutung statt nach Werkzeug (für Oberfläche, HTML-Export und Textausgabe).

Angelehnt an ExifTools Gruppenfamilie 2 (Author, Time, Location, Camera, Image, Video, Audio, Document …) und an
den Windows-Reiter „Details“ (Beschreibung, Ursprung, Bild, Kamera, Datei). Der Bericht selbst bleibt nach Quelle
gegliedert (``Report.groups``); hier wird nur festgelegt, in welchem Abschnitt jedes Feld erscheint. Innerhalb eines
Abschnitts stehen die Felder weiter nach Quelle zusammen („ExifTool · IFD0“, „MediaInfo · Video“ …), damit gleich
benannte Felder aus verschiedenen Quellen unterscheidbar bleiben.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from .model import Field, Report
from .sensitive import (CAT_DEVICE, CAT_DEVICE_ID, CAT_HIDDEN, CAT_IMAGE, CAT_LINK_ID, CAT_PATH, CAT_PERSON,
                        CAT_PLACE, CAT_PROMPT, CAT_SECRET, CAT_SOFTWARE, CAT_TEXT, CAT_TIME)

# Reihenfolge der Abschnitte: erst was etwas über Person, Ort und Herkunft verrät, dann Inhalt, Datei, Technik
SECTIONS: list[tuple[str, str]] = [
    ("beschreibung", "Beschreibung"),
    ("personen", "Personen"),
    ("ort", "Ort"),
    ("zeit", "Zeit"),
    ("geraet", "Kamera und Gerät"),
    ("herkunft", "Herkunft und Software"),
    ("eingebettet", "Eingebettete Daten"),
    ("bild", "Bild"),
    ("video", "Video"),
    ("audio", "Audio"),
    ("dokument", "Dokument"),
    ("datei", "Datei"),
    ("technik", "Technik"),
]
TITLES = dict(SECTIONS)

_BY_CAT = {CAT_TEXT: "beschreibung", CAT_PERSON: "personen", CAT_PLACE: "ort", CAT_TIME: "zeit",
           CAT_DEVICE: "geraet", CAT_DEVICE_ID: "geraet", CAT_SOFTWARE: "herkunft", CAT_LINK_ID: "herkunft",
           CAT_PROMPT: "herkunft", CAT_IMAGE: "eingebettet", CAT_PATH: "herkunft", CAT_HIDDEN: "beschreibung",
           CAT_SECRET: "personen"}

# ExifTool-Gruppenfamilie 2 → Abschnitt (Other/Unknown: nach Gruppe bzw. Dateiart, siehe _topic_section)
_BY_TOPIC = {"Location": "ort", "Time": "zeit", "Author": "personen", "Camera": "geraet", "Image": "bild",
             "Video": "video", "Audio": "audio", "Document": "dokument", "Printing": "dokument",
             "Preview": "eingebettet"}

# Eigene Gruppen, die geschlossen in einen Abschnitt gehören (Präfix des Gruppennamens)
_FIXED = {
    "Datei": "datei", "Dateityp": "datei", "Dateiname": "datei",
    "Alternative Datenströme": "herkunft", "Erweiterte Attribute": "herkunft", "AppleDouble": "herkunft",
    "Standort (GPS)": "ort", "Telemetrie (GPS-Verlauf)": "ort", "Aufnahmezeit": "zeit",
    "KI-Kennzeichen": "herkunft", "C2PA (Content Credentials)": "herkunft", "iTunes-Kauf": "personen",
    "Vorschaubilder": "eingebettet", "Zusatzteile": "eingebettet", "MKV-Anhänge": "eingebettet",
    "Lesbare Texte": "eingebettet", "Angehängte Daten": "eingebettet", "Eingebettete Dateien": "eingebettet",
    "Telemetrie (Sensoren)": "geraet", "JPEG-Speicherung": "bild", "Kodierung": "audio",
    "Struktur": "technik", "Prüfsummen": "technik", "Entropie": "technik", "ExifTool: Hinweise": "technik",
    "PDF-Anhänge": "eingebettet", "PDF-Schriften": "dokument", "Makros": "eingebettet",
    "Eingebettetes Paket": "eingebettet", "OLE-Streams": "technik",
    "Mögliche Geheimnisse": "personen", "ICNS-Symbol": "bild",
    "ZIP-Inhalt": "dokument", "TAR-Inhalt": "dokument", "7z-Inhalt": "dokument", "RAR-Inhalt": "dokument",
    "CAB-Inhalt": "dokument", "ISO-Inhalt": "dokument",
}
# Eigene Gruppen mit gemischtem Inhalt: Feld nach Kategorie, sonst dieser Abschnitt
_DEFAULT = {"SVG-Spuren": "herkunft", "Apple-Kennungen": "herkunft", "ID3-Tag": "audio", "ID3v1-Tag": "audio",
            "APE-Tag": "audio", "Broadcast-WAV": "audio", "Texte aus der Struktur": "beschreibung",
            "PDF-Dokument": "dokument", "PDF-Fassungen": "herkunft", "PDF-Kommentare": "beschreibung",
            "PDF-Formular": "beschreibung", "PDF-Signaturen": "personen", "PDF-Skripte und Aktionen": "dokument",
            "Office-Dokument": "dokument", "Office-Kommentare": "beschreibung", "Office-Änderungen": "beschreibung",
            "Office-Verknüpfungen": "herkunft", "Office-Fassungen": "herkunft", "Office-Speicherverlauf": "herkunft",
            "OLE-Datei": "dokument",
            "Textdatei": "dokument", "Quellcode": "herkunft", "Projektdatei": "herkunft", "Jupyter-Notebook": "dokument",
            "Lesezeichen/Alias": "herkunft", "Ordnerdaten (.DS_Store)": "herkunft", "Provisioning-Profil": "herkunft",
            "Verknüpfung (LNK)": "herkunft", "Internetverknüpfung (URL)": "herkunft",
            "Geodaten": "ort", "Torrent": "dokument", "Torrent: Dateien": "dokument",
            "E-Mail: Serverweg": "herkunft", "E-Mail": "dokument", "Mail-Postfach": "dokument",
            "Outlook-Nachricht": "dokument", "E-Book": "dokument", "E-Book: Kauf und Kopierschutz": "personen",
            "Kindle-E-Book": "dokument", "Schrift": "dokument", "SQLite-Datenbank": "dokument", "SQLite": "dokument",
            "iWork-Dokument": "dokument", "plist-Inhalt": "dokument", "Disk-Image": "dokument",
            "Windows-Programm": "dokument", "Linux-Programm (ELF)": "dokument", "macOS-Programm (Mach-O)": "dokument",
            "Go-Bauinfos": "herkunft", "Java": "dokument", "Python-Bytecode": "dokument", "WebAssembly": "dokument",
            "Code-Signatur": "herkunft", "ZIP-Archiv": "dokument", "TAR-Archiv": "dokument",
            "7z-Archiv": "dokument", "RAR-Archiv": "dokument", "CAB-Archiv": "dokument", "ISO-Abbild": "dokument",
            "Komprimierte Datei": "dokument", "Schlüsseldatei": "dokument", "Zertifikat": "dokument",
            "Zertifikatsanfrage (CSR)": "dokument", "Sperrliste (CRL)": "dokument", "Signatur (PKCS#7/CMS)": "dokument",
            "PKCS#12-Speicher": "dokument", "Java-Schlüsselspeicher": "dokument", "SSH-Schlüssel": "dokument",
            "PGP-Schlüssel": "dokument", "3D/CAD-Datei": "dokument", "3D/CAD: Dateiverweise": "herkunft",
            "3D/CAD: Objekte und Materialien": "dokument", "3D/CAD: weitere Angaben": "dokument"}


def _prefix_lookup(table: dict[str, str], group: str) -> str | None:
    for prefix, sec in table.items():
        if group == prefix or group.startswith((prefix + " ", prefix + ":")):
            return sec
    return None


def _family_section(family: str) -> str:
    return {"image": "bild", "raw": "bild", "video": "video", "audio": "audio"}.get(family, "dokument")


def _topic_section(group: str, f: Field, family: str) -> str:
    """Abschnitt für Felder von ExifTool, MediaInfo und ffprobe ohne aussagekräftige Kategorie."""
    if group.startswith("ExifTool: "):
        sec = _BY_TOPIC.get(f.topic)
        if sec == "bild" and family == "video":
            return "video"  # Bildangaben der Videospur (Abmessungen, Kodierer)
        if sec:
            return sec
        return "datei" if group == "ExifTool: File" else _family_section(family)
    topic = f.topic.lower()  # MediaInfo: Spurart, ffprobe: Container oder Spurart
    if topic == "video":
        return "video"
    if topic == "audio":
        return "audio"
    if topic == "image":
        return "bild"
    return _family_section(family)


def section_of(group: str, f: Field, family: str) -> str:
    fixed = _prefix_lookup(_FIXED, group)
    if fixed:
        return fixed
    cat = _BY_CAT.get(f.cat)
    if f.cat == CAT_TIME and f.topic and f.topic != "Time" and group.startswith("ExifTool: "):
        cat = None  # z. B. „…Date“ in Kamera-Einstellungen: ExifTool weiß es genauer
    if cat:
        return cat
    default = _prefix_lookup(_DEFAULT, group)
    if default:
        return default
    if group.startswith(("ExifTool: ", "MediaInfo: ", "ffprobe: ")):
        return _topic_section(group, f, family)
    return "technik"


def source_label(group: str) -> str:
    for tool in ("ExifTool", "MediaInfo", "ffprobe"):
        if group.startswith(tool + ": "):
            return f"{tool} · {group[len(tool) + 2:]}"
    return group


@dataclass
class Part:
    group: str  # Schlüssel in Report.groups
    label: str  # Quelle für die Zwischenüberschrift
    idx: list[int] = field(default_factory=list)  # Positionen der Felder in Report.groups[group]


@dataclass
class Section:
    key: str
    title: str
    parts: list[Part] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def sections(r: Report) -> list[Section]:
    """Abschnitte in fester Reihenfolge; leere Abschnitte fehlen. Innerhalb: Quellen in Berichtsreihenfolge."""
    out: dict[str, Section] = {}
    for group, fields in r.groups.items():
        for i, f in enumerate(fields):
            key = section_of(group, f, r.family)
            sec = out.setdefault(key, Section(key, TITLES[key]))
            if not sec.parts or sec.parts[-1].group != group:
                sec.parts.append(Part(group, source_label(group)))
            sec.parts[-1].idx.append(i)
    return [out[k] for k, _ in SECTIONS if k in out]


def section_fields(r: Report, sec: Section) -> list[tuple[Part, list[Field]]]:
    return [(p, [r.groups[p.group][i] for i in p.idx]) for p in sec.parts]
