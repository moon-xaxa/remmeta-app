"""Feldkatalog für „Übertragen“ (PLAN-UEBERTRAGEN.md Abschnitt 5).

Jede Gruppe weiß pro **Zielart**, welche Tags sie schreibt und aus welchen Tags der Quelle der Wert kommt.
Zielarten: ``qt`` (MP4/MOV/3GP/M4A), ``exif`` (Bilder), ``pdf``, ``xmp`` (GIF: nur XMP); dazu (Ü4a, eigener
Schreiber ``audiotags`` statt ExifTool) ``vorbis`` (FLAC, Ogg Vorbis/Opus), ``riffinfo`` (WAV) und ``id3`` (MP3;
Ziel-Tags ``ID3:…`` passen beim Nachprüfen auf ``ID3v2_3`` und ``ID3v2_4``) und ``matroska`` (MKV/WebM: globale
Tags wie ``TITLE``, ``DATE_RECORDED``, dazu ``Info/Title`` und ``Info/DateUTC``; Ort und Gerät haben in Matroska kein
Standardfeld). Andere Typen
können nichts in der Datei speichern; dort gehen nur die Dateidaten.

Umwandlungen (``Target.conv``):
- ``utc``: QuickTime-Zeit (laut Standard UTC). Wird immer **mit Zone** und ``-api QuickTimeUTC`` geschrieben.
- ``keys``: Apple ``Keys:CreationDate``, Ortszeit mit Zone; nur wenn die Zone bekannt ist (nicht angenommen).
- ``zoned``: mit Zone, falls bekannt, sonst Ortszeit (XMP, PDF).
- ``local``: Ortszeit ohne Zone (EXIF).
- ``isodate``: Ortszeit ohne Zone als ``2026-12-01T14:30:00`` (Vorbis ``DATE``).
- ``riffdate``: Ortszeit ohne Zone als ``2026-12-01 14:30:00`` (WAV ``ICRD``).
- ``offset``: EXIF ``OffsetTime*`` (``+02:00``); nur wenn die Zone bekannt ist.
- ``gps_*``: aus der Position der Quelle berechnet.
- ``copy``: unverändert aus dem ersten vorhandenen Quell-Tag (``-ZIEL<QUELLE``, ExifTool wandelt um).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..inspect.model import RISK_INFO, RISK_WARN

QT_KINDS = frozenset({"mp4", "mov", "3gp", "m4a"})
EXIF_KINDS = frozenset({"jpeg", "tiff", "png", "webp", "heic", "avif", "jxl", "psd", "raw", "cr3"})
IPTC_KINDS = frozenset({"jpeg", "tiff", "psd"})


def zielart(kind: str) -> str | None:
    from .audiotags import zielart as audio_zielart

    if za := audio_zielart(kind):
        return za
    if kind in QT_KINDS:
        return "qt"
    if kind in EXIF_KINDS:
        return "exif"
    if kind == "pdf":
        return "pdf"
    if kind == "gif":
        return "xmp"
    return None


# Gruppen, deren Tags das Ziel aufnehmen kann („Weitere Felder“ bei „Alles“)
WRITABLE_GROUPS: dict[str, tuple[str, ...]] = {
    "qt": ("Keys", "UserData", "ItemList", "XMP-"),
    "exif": ("IFD0", "ExifIFD", "GPS", "XMP-", "IPTC"),
    "pdf": ("PDF", "XMP-"),
    "xmp": ("XMP-",),
    "vorbis": (),
    "riffinfo": (),
    "id3": (),
    "matroska": (),
}

# Quell-Tags, die bei Audio-Zielen zusätzlich gelten (ohne Gruppe: jede Gruppe, z. B. ID3v2_3:Title)
_AUDIO_DATES = ("Vorbis:Date", "RIFF:DateCreated", "ID3v2_4:RecordingTime", "ItemList:ContentCreateDate")
_TITLE = ("ItemList:Title", "UserData:Title", "Keys:Title", "XMP-dc:Title", "XPTitle", "ObjectName", "Title")
_DESCRIPTION = ("XMP-dc:Description", "ItemList:Description", "Keys:Description", "ImageDescription",
                "Caption-Abstract", "Description", "RIFF:Subject", "PDF:Subject", "XPSubject")
# Nicht „Subject“ ohne Gruppe: XMP-dc:Subject sind Stichwörter (TB1d2: „Budapest“ landete als Beschreibung im MKV).
_COMMENT = ("ItemList:Comment", "UserData:Comment", "UserComment", "XPComment", "Comment")
_ARTIST = ("ItemList:Artist", "UserData:Artist", "XMP-dc:Creator", "By-line", "Artist")
_COPYRIGHT = ("ItemList:Copyright", "UserData:Copyright", "XMP-dc:Rights", "CopyrightNotice", "Copyright")


@dataclass(frozen=True)
class Target:
    tag: str  # was geschrieben wird; ohne Gruppe (z. B. "TrackCreateDate") = in allen Spuren
    conv: str
    sources: tuple[str, ...] = ()  # bevorzugte Quell-Tags ("Gruppe:Tag" oder "Tag" = beliebige Gruppe)
    moment: str = "create"  # bei Zeiten: "create" oder "modify"
    fallback: bool = True  # bei Zeiten/GPS: berechneten Wert nehmen, wenn kein Quell-Tag passt
    kinds: frozenset[str] | None = None  # nur für diese Dateitypen (z. B. IPTC)


@dataclass(frozen=True)
class Group:
    key: str
    label: str
    note: str = ""
    risk: str = ""
    targets: dict[str, tuple[Target, ...]] = field(default_factory=dict)


def T(tag, conv="copy", *sources, **kw) -> Target:  # noqa: N802 - kurze Schreibweise für den Katalog
    return Target(tag, conv, tuple(sources), **kw)


def _copy(*tags: str, kinds=None) -> tuple[Target, ...]:
    """Tags, die nur übernommen werden, wenn die Quelle genau dieses Tag hat."""
    return tuple(T(t, "copy", t, kinds=kinds) for t in tags)


# --- Dateidaten -------------------------------------------------------------------------------------

FS_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("datei_erstellt", "Erstellt", "created"),
    ("datei_geaendert", "Geändert", "modified"),
    ("datei_zugriff", "Letzter Zugriff", "accessed"),
)
FS_GROUP = "dateidaten"

# --- Gruppen in der Datei ------------------------------------------------------------------------------

_XMP_DATE_CREATE = (T("XMP-xmp:CreateDate", "zoned", "XMP-xmp:CreateDate"),)
_XMP_DATE_MODIFY = (T("XMP-xmp:ModifyDate", "zoned", "XMP-xmp:ModifyDate", moment="modify"),)

GROUPS: tuple[Group, ...] = (
    Group(
        "aufnahmedatum", "Aufnahmedatum", "Wann aufgenommen bzw. erstellt (in der Datei)", RISK_INFO,
        {
            "qt": (
                T("QuickTime:CreateDate", "utc", "QuickTime:CreateDate"),
                T("TrackCreateDate", "utc", "TrackCreateDate", "QuickTime:CreateDate"),
                T("MediaCreateDate", "utc", "MediaCreateDate", "QuickTime:CreateDate"),
                T("Keys:CreationDate", "keys", "Keys:CreationDate"),
                *_copy("UserData:DateTimeOriginal", "ItemList:ContentCreateDate"),
                *_copy("XMP-xmp:CreateDate", "XMP-photoshop:DateCreated", "XMP-exif:DateTimeOriginal"),
            ),
            "exif": (
                T("ExifIFD:DateTimeOriginal", "local", "ExifIFD:DateTimeOriginal"),
                T("ExifIFD:CreateDate", "local", "ExifIFD:CreateDate", "ExifIFD:DateTimeOriginal"),
                T("ExifIFD:OffsetTimeOriginal", "offset", "OffsetTimeOriginal"),
                T("ExifIFD:OffsetTimeDigitized", "offset", "OffsetTimeDigitized", "OffsetTimeOriginal"),
                *_copy("ExifIFD:SubSecTimeOriginal", "ExifIFD:SubSecTimeDigitized"),
                *_copy("XMP-xmp:CreateDate", "XMP-photoshop:DateCreated", "XMP-exif:DateTimeOriginal"),
                *_copy("IPTC:DateCreated", "IPTC:TimeCreated", "IPTC:DigitalCreationDate",
                       "IPTC:DigitalCreationTime", kinds=IPTC_KINDS),
            ),
            "pdf": (T("PDF:CreateDate", "zoned", "PDF:CreateDate"), *_XMP_DATE_CREATE),
            "xmp": _XMP_DATE_CREATE,
            "vorbis": (T("Vorbis:Date", "isodate", *_AUDIO_DATES),),
            "riffinfo": (T("RIFF:DateCreated", "riffdate", "RIFF:DateCreated", *_AUDIO_DATES),),
            "id3": (T("ID3:RecordingTime", "isodate", *_AUDIO_DATES),),
            "matroska": (T("Info:DateTimeOriginal", "utc", "Info:DateTimeOriginal"),
                         T("Matroska:DateTimeOriginal", "riffdate", "Matroska:DateTimeOriginal", *_AUDIO_DATES)),
        },
    ),
    Group(
        "aenderungsdatum", "Änderungsdatum in der Datei", "Zuletzt geändert laut Datei (nicht Dateisystem)",
        RISK_INFO,
        {
            "qt": (
                T("QuickTime:ModifyDate", "utc", "QuickTime:ModifyDate", moment="modify"),
                T("TrackModifyDate", "utc", "TrackModifyDate", "QuickTime:ModifyDate", moment="modify"),
                T("MediaModifyDate", "utc", "MediaModifyDate", "QuickTime:ModifyDate", moment="modify"),
                *_copy("XMP-xmp:ModifyDate"),
            ),
            "exif": (
                T("IFD0:ModifyDate", "local", "IFD0:ModifyDate", moment="modify"),
                T("ExifIFD:OffsetTime", "offset", "OffsetTime", moment="modify"),
                *_copy("ExifIFD:SubSecTime", "XMP-xmp:ModifyDate"),
            ),
            "pdf": (T("PDF:ModifyDate", "zoned", "PDF:ModifyDate", moment="modify"), *_XMP_DATE_MODIFY),
            "xmp": _XMP_DATE_MODIFY,
        },
    ),
    Group(
        "ort", "Ort (GPS)", "Koordinaten und Höhe des Aufnahmeorts", RISK_WARN,
        {
            "qt": (T("Keys:GPSCoordinates", "gps_coords"), T("UserData:GPSCoordinates", "gps_coords")),
            "exif": (
                T("GPS:GPSLatitude", "gps_lat"), T("GPS:GPSLatitudeRef", "gps_latref"),
                T("GPS:GPSLongitude", "gps_lon"), T("GPS:GPSLongitudeRef", "gps_lonref"),
                T("GPS:GPSAltitude", "gps_alt"), T("GPS:GPSAltitudeRef", "gps_altref"),
                *_copy("GPS:GPSDateStamp", "GPS:GPSTimeStamp", "GPS:GPSImgDirection", "GPS:GPSImgDirectionRef",
                       "GPS:GPSDestBearing", "GPS:GPSDestBearingRef", "GPS:GPSHPositioningError",
                       "GPS:GPSSpeed", "GPS:GPSSpeedRef"),
            ),
            "pdf": (T("XMP-exif:GPSLatitude", "xmp_lat"), T("XMP-exif:GPSLongitude", "xmp_lon"),
                    T("XMP-exif:GPSAltitude", "xmp_alt"), T("XMP-exif:GPSAltitudeRef", "gps_altref")),
            "xmp": (T("XMP-exif:GPSLatitude", "xmp_lat"), T("XMP-exif:GPSLongitude", "xmp_lon"),
                    T("XMP-exif:GPSAltitude", "xmp_alt"), T("XMP-exif:GPSAltitudeRef", "gps_altref")),
        },
    ),
    Group(
        "ortsname", "Ortsname", "Stadt, Land, Ortsbezeichnung als Text", RISK_WARN,
        {
            "qt": (
                T("Keys:LocationName", "copy", "Keys:LocationName", "XMP-iptcCore:Location", "Sub-location",
                  "City"),
                T("XMP-photoshop:City", "copy", "XMP-photoshop:City", "City"),
                T("XMP-photoshop:Country", "copy", "XMP-photoshop:Country", "Country",
                  "Country-PrimaryLocationName"),
            ),
            **{za: (
                T("XMP-photoshop:City", "copy", "XMP-photoshop:City", "City"),
                T("XMP-photoshop:State", "copy", "XMP-photoshop:State", "State", "Province-State"),
                T("XMP-photoshop:Country", "copy", "XMP-photoshop:Country", "Country",
                  "Country-PrimaryLocationName"),
                T("XMP-iptcCore:Location", "copy", "XMP-iptcCore:Location", "Sub-location", "Keys:LocationName"),
                T("XMP-iptcCore:CountryCode", "copy", "XMP-iptcCore:CountryCode", "Country-PrimaryLocationCode"),
            ) for za in ("exif", "pdf", "xmp")},
            "vorbis": (T("Vorbis:Location", "copy", "Vorbis:Location", "Keys:LocationName", "XMP-iptcCore:Location",
                         "Sub-location", "City"),),
        },
    ),
    Group(
        "geraet", "Gerät", "Hersteller, Modell, Objektiv, Seriennummer", RISK_WARN,
        {
            "qt": (
                T("Keys:Make", "copy", "Keys:Make", "Make"),
                T("Keys:Model", "copy", "Keys:Model", "Model"),
                *_copy("Keys:Software", "UserData:Make", "UserData:Model"),
            ),
            "exif": (
                T("IFD0:Make", "copy", "IFD0:Make", "Make"),
                T("IFD0:Model", "copy", "IFD0:Model", "Model"),
                T("ExifIFD:LensMake", "copy", "LensMake"),
                T("ExifIFD:LensModel", "copy", "LensModel"),
                T("ExifIFD:LensInfo", "copy", "LensInfo"),
                T("ExifIFD:SerialNumber", "copy", "ExifIFD:SerialNumber", "SerialNumber", "BodySerialNumber"),
                T("ExifIFD:LensSerialNumber", "copy", "LensSerialNumber"),
            ),
        },
    ),
    Group(
        "kamera", "Kameraeinstellungen", "Belichtung, Blende, ISO, Brennweite, Blitz", "",
        {
            "exif": tuple(T(f"ExifIFD:{t}", "copy", f"ExifIFD:{t}") for t in (
                "ExposureTime", "FNumber", "ISO", "FocalLength", "FocalLengthIn35mmFormat", "Flash",
                "WhiteBalance", "ExposureProgram", "ExposureCompensation", "MeteringMode", "ExposureMode",
                "SceneCaptureType", "BrightnessValue", "ApertureValue", "ShutterSpeedValue", "DigitalZoomRatio")),
        },
    ),
    Group(
        "beschreibung", "Beschreibung", "Titel, Beschreibung, Stichwörter, Kommentar, Bewertung", "",
        {
            "qt": (
                T("ItemList:Title", "copy", "ItemList:Title", "UserData:Title", "Keys:Title", "XMP-dc:Title",
                  "XPTitle", "ObjectName"),
                T("ItemList:Description", "copy", "ItemList:Description", "Keys:Description",
                  "XMP-dc:Description", "ImageDescription", "Caption-Abstract"),
                T("ItemList:Comment", "copy", "ItemList:Comment", "UserData:Comment", "UserComment",
                  "XPComment"),
                T("XMP-dc:Subject", "copy", "XMP-dc:Subject", "Keywords", "XPKeywords"),
                T("XMP-xmp:Rating", "copy", "XMP-xmp:Rating", "Rating"),
            ),
            "exif": (
                T("XMP-dc:Title", "copy", "XMP-dc:Title", "ItemList:Title", "UserData:Title", "Keys:Title",
                  "XPTitle", "ObjectName"),
                T("XMP-dc:Description", "copy", "XMP-dc:Description", "IFD0:ImageDescription",
                  "ItemList:Description", "Keys:Description", "Caption-Abstract"),
                T("IFD0:ImageDescription", "copy", "IFD0:ImageDescription", "XMP-dc:Description",
                  "ItemList:Description", "Keys:Description"),
                T("XMP-dc:Subject", "copy", "XMP-dc:Subject", "Keywords", "XPKeywords"),
                T("ExifIFD:UserComment", "copy", "ExifIFD:UserComment", "ItemList:Comment", "UserData:Comment",
                  "XPComment"),
                T("XMP-xmp:Rating", "copy", "XMP-xmp:Rating", "Rating"),
                *_copy("IPTC:ObjectName", "IPTC:Caption-Abstract", "IPTC:Keywords", "IPTC:Headline",
                       kinds=IPTC_KINDS),
            ),
            "pdf": (
                T("PDF:Title", "copy", "PDF:Title", "XMP-dc:Title", "ItemList:Title", "Title"),
                T("PDF:Subject", "copy", "PDF:Subject", "XMP-dc:Description", "ImageDescription"),
                T("PDF:Keywords", "copy", "PDF:Keywords", "Keywords", "XMP-dc:Subject"),
                T("XMP-dc:Title", "copy", "XMP-dc:Title", "PDF:Title"),
                T("XMP-dc:Description", "copy", "XMP-dc:Description", "PDF:Subject"),
            ),
            "xmp": (
                T("XMP-dc:Title", "copy", "XMP-dc:Title", "ItemList:Title", "XPTitle", "ObjectName"),
                T("XMP-dc:Description", "copy", "XMP-dc:Description", "ImageDescription", "ItemList:Description"),
                T("XMP-dc:Subject", "copy", "XMP-dc:Subject", "Keywords", "XPKeywords"),
            ),
            "vorbis": (
                T("Vorbis:Title", "copy", "Vorbis:Title", *_TITLE),
                T("Vorbis:Description", "copy", "Vorbis:Description", *_DESCRIPTION),
                T("Vorbis:Comment", "copy", "Vorbis:Comment", "RIFF:Comment", *_COMMENT),
            ),
            "matroska": (
                T("Info:Title", "copy", "Info:Title", "Matroska:Title", *_TITLE),
                T("Matroska:Title", "copy", "Matroska:Title", "Info:Title", *_TITLE),
                T("Matroska:Description", "copy", "Matroska:Description", *_DESCRIPTION),
                T("Matroska:Comment", "copy", "Matroska:Comment", *_COMMENT),
            ),
            "id3": (
                T("ID3:Title", "copy", *_TITLE),
                T("ID3:Comment", "copy", "Vorbis:Comment", "RIFF:Comment", *_COMMENT),
            ),
            "riffinfo": (
                T("RIFF:Title", "copy", "RIFF:Title", *_TITLE),
                T("RIFF:Subject", "copy", "RIFF:Subject", *_DESCRIPTION),
                T("RIFF:Comment", "copy", "RIFF:Comment", "Vorbis:Comment", *_COMMENT),
                T("RIFF:Keywords", "copy", "RIFF:Keywords", "XMP-dc:Subject", "Keywords", "XPKeywords"),
            ),
        },
    ),
    Group(
        "urheber", "Urheber", "Name der Urheberin/des Urhebers, Copyright", RISK_WARN,
        {
            "qt": (
                T("ItemList:Artist", "copy", "ItemList:Artist", "UserData:Artist", "Artist", "XMP-dc:Creator",
                  "By-line"),
                T("ItemList:Copyright", "copy", "ItemList:Copyright", "UserData:Copyright", "Copyright",
                  "XMP-dc:Rights", "CopyrightNotice"),
            ),
            "exif": (
                T("IFD0:Artist", "copy", "IFD0:Artist", "ItemList:Artist", "UserData:Artist", "XMP-dc:Creator",
                  "By-line"),
                T("IFD0:Copyright", "copy", "IFD0:Copyright", "ItemList:Copyright", "XMP-dc:Rights",
                  "CopyrightNotice"),
                T("XMP-dc:Creator", "copy", "XMP-dc:Creator", "Artist", "By-line"),
                T("XMP-dc:Rights", "copy", "XMP-dc:Rights", "Copyright", "CopyrightNotice"),
            ),
            "pdf": (
                T("PDF:Author", "copy", "PDF:Author", "XMP-dc:Creator", "Artist", "Author"),
                T("XMP-dc:Creator", "copy", "XMP-dc:Creator", "PDF:Author", "Artist"),
                T("XMP-dc:Rights", "copy", "XMP-dc:Rights", "Copyright"),
            ),
            "xmp": (
                T("XMP-dc:Creator", "copy", "XMP-dc:Creator", "Artist", "By-line"),
                T("XMP-dc:Rights", "copy", "XMP-dc:Rights", "Copyright"),
            ),
            "vorbis": (T("Vorbis:Artist", "copy", "Vorbis:Artist", *_ARTIST),
                       T("Vorbis:Copyright", "copy", "Vorbis:Copyright", *_COPYRIGHT)),
            "riffinfo": (T("RIFF:Artist", "copy", "RIFF:Artist", *_ARTIST),
                         T("RIFF:Copyright", "copy", "RIFF:Copyright", *_COPYRIGHT)),
            "id3": (T("ID3:Artist", "copy", *_ARTIST), T("ID3:Copyright", "copy", *_COPYRIGHT)),
            "matroska": (T("Matroska:Artist", "copy", "Matroska:Artist", *_ARTIST),
                         T("Matroska:Copyright", "copy", "Matroska:Copyright", *_COPYRIGHT)),
        },
    ),
    Group(
        "musik", "Musik", "Album, Titelnummer, Genre", "",
        {
            "qt": _copy("ItemList:Album", "ItemList:Genre", "ItemList:TrackNumber"),
            "vorbis": (T("Vorbis:Album", "copy", "Vorbis:Album", "RIFF:Product", "Album"),
                       T("Vorbis:TrackNumber", "copy", "Vorbis:TrackNumber", "TrackNumber", "Track"),
                       T("Vorbis:Genre", "copy", "Vorbis:Genre", "Genre")),
            "riffinfo": (T("RIFF:Product", "copy", "RIFF:Product", "Vorbis:Album", "Album"),
                         T("RIFF:TrackNumber", "copy", "RIFF:TrackNumber", "TrackNumber", "Track"),
                         T("RIFF:Genre", "copy", "RIFF:Genre", "Genre")),
            "id3": (T("ID3:Album", "copy", "Album", "RIFF:Product"), T("ID3:Track", "copy", "Track", "TrackNumber"),
                    T("ID3:Genre", "copy", "Genre")),
        },
    ),
    Group(
        "apple", "Apple-Kennungen", "Live-Photo-Verknüpfung (Fotos-App kann Video und Foto koppeln)", RISK_INFO,
        {"qt": (T("Keys:ContentIdentifier", "copy", "Keys:ContentIdentifier", "ContentIdentifier"),)},
    ),
    Group(
        "herstellerdaten", "Herstellerdaten", "Kamera-interne Daten als Block (MakerNotes)", RISK_WARN,
        {"exif": (T("MakerNotes", "makernotes"),)},
    ),
)

GROUP_BY_KEY = {g.key: g for g in GROUPS}
REST_GROUP = "weitere"

PRESETS: dict[str, tuple[str, ...]] = {
    "datum": (FS_GROUP, "aufnahmedatum", "aenderungsdatum"),
    "datum-ort": (FS_GROUP, "aufnahmedatum", "aenderungsdatum", "ort", "ortsname"),
    "ort": ("ort", "ortsname"),
    "alles": (FS_GROUP, *(g.key for g in GROUPS), REST_GROUP),
}
PRESET_LABELS = {"datum": "Nur Datum", "datum-ort": "Datum + Ort", "ort": "Nur Ort", "alles": "Alles Übertragbare"}

# --- Nie übertragen (gehört zum Ziel, Abschnitt 5.3) --------------------------------------------------

EXCLUDED_TAGS = frozenset({
    # Drehung: Wandler drehen die Pixel oft schon
    "Orientation", "Rotation", "MatrixStructure",
    # Kodierung/Abmessungen des Ziels
    "ImageWidth", "ImageHeight", "ExifImageWidth", "ExifImageHeight", "PixelXDimension", "PixelYDimension",
    "XResolution", "YResolution", "ResolutionUnit", "BitsPerSample", "Compression", "PhotometricInterpretation",
    "SamplesPerPixel", "PlanarConfiguration", "YCbCrSubSampling", "YCbCrPositioning", "ColorSpace",
    "ComponentsConfiguration", "ExifVersion", "FlashpixVersion", "InteropIndex", "InteropVersion",
    "Gamma", "ColorProfiles", "CompressorName", "BitDepth", "AudioChannels", "AudioSampleRate",
    "Duration", "TrackDuration", "MediaDuration", "PreviewTime", "PreviewDuration", "PosterTime",
    "SelectionTime", "SelectionDuration", "CurrentTime", "Balance", "TrackVolume", "TrackLayer", "GraphicsMode",
    "OpColor", "HandlerType", "HandlerDescription", "HandlerVendorID", "HandlerClass", "NextTrackID",
    # Schreibprogramm des Ziels
    "Encoder", "EncodingTool", "EncodedWith", "Software", "SoftwareVersion", "WriterApp", "MuxingApp",
    "CreatorTool", "Producer", "XMPToolkit", "ProcessingSoftware",
    "HistorySoftwareAgent",
    # Vorschaubilder zeigen die Pixel der Quelle
    "ThumbnailImage", "ThumbnailOffset", "ThumbnailLength", "PreviewImage", "PreviewImageStart",
    "PreviewImageLength", "JpgFromRaw", "OtherImage", "CoverArt",
    # Identität/Bearbeitungsverlauf der Quelldatei
    "DocumentID", "InstanceID", "OriginalDocumentID", "DerivedFrom", "History",
    # Struktur-Zeiger
    "ExifOffset", "GPSInfo", "MakerNoteOffset", "OffsetSchema",
})
EXCLUDED_GROUPS = ("XMP-xmpMM", "XMP-mwg-rs", "XMP-crs", "XMP-crd", "XMP-x", "XMP-tiff", "PrintIM",
                   "ICC_Profile", "ICC-")


def is_excluded(group: str, tag: str) -> bool:
    return tag in EXCLUDED_TAGS or any(group == g or group.startswith(g) for g in EXCLUDED_GROUPS if g)
