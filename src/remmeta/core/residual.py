"""Nachkontrolle (PLAN.md Abschnitt 7 und 8): Was ExifTool in der bereinigten Kopie noch findet, wird gegen eine
**enge** Liste harmloser Angaben geprüft. Alles andere wird als Hinweis gemeldet – lieber einer zu viel.

Harmlos heißt: beschreibt nur Datei, Bildaufbau, Kodierung oder Farbdarstellung (Orientation, ICC-Farbdaten,
Animation), nichts über Person, Gerät, Ort, Zeit oder Bearbeitung.
"""

from __future__ import annotations

import re

# Gruppen, die ExifTool selbst erzeugt bzw. aus Dateisystem/anderen Tags ableitet, und reine ICC-Farbdaten
# (Primärfarben, Messbedingungen, Betrachtungsbedingungen, Farbmitteltabelle)
_FREE_GROUPS = {"System", "ExifTool", "Composite", "ICC-chrm", "ICC-meas", "ICC-view", "ICC-clrt"}

_ALLOWED: dict[str, set[str]] = {
    "File": {"FileType", "FileTypeExtension", "MIMEType", "ImageWidth", "ImageHeight", "EncodingProcess",
             "BitsPerSample", "ColorComponents", "YCbCrSubSampling", "ExifByteOrder"},
    "JFIF": {"JFIFVersion", "ResolutionUnit", "XResolution", "YResolution"},
    # Adobe-Segment (APP14): nötig für die Farbumrechnung bei CMYK-JPEGs (TB1b)
    "Adobe": {"DCTEncodeVersion", "APP14Flags0", "APP14Flags1", "ColorTransform"},
    "IFD0": {"Orientation", "YCbCrPositioning"},
    "PNG": {"ImageWidth", "ImageHeight", "BitDepth", "ColorType", "Compression", "Filter", "Interlace",
            "SignificantBits", "Gamma", "WhitePointX", "WhitePointY", "RedX", "RedY", "GreenX", "GreenY", "BlueX",
            "BlueY", "SRGBRendering", "PixelsPerUnitX", "PixelsPerUnitY", "PixelUnits", "BackgroundColor",
            "Transparency", "AnimationFrames", "AnimationPlays", "ProfileName", "Palette",
            # TB1d: Palettenvorschlag (sPLT) und Farbhäufigkeit (hIST), reine Bilddaten
            "SuggestedPalette", "PaletteHistogram"},
    "PNG-cICP": {"ColorPrimaries", "TransferCharacteristics", "MatrixCoefficients", "VideoFullRangeFlag"},
    "PNG-pHYs": {"PixelsPerUnitX", "PixelsPerUnitY", "PixelUnits"},
    "RIFF": {"WebP_Flags", "ImageWidth", "ImageHeight", "VP8Version", "HorizontalScale", "VerticalScale",
             "BackgroundColor", "AnimationLoopCount", "Duration", "AlphaPreprocessing", "AlphaFiltering",
             "AlphaCompression", "AlphaIsUsed",
             # WAV (fmt/fact; bei RF64/BW64 die Größen aus ds64)
             "Encoding", "NumChannels", "SampleRate", "AvgBytesPerSec", "BitsPerSample", "NumberOfSamples",
             "RIFFSize64", "DataSize64", "NumberOfSamples64"},
    # Audio (M3a): Kodierung, Abtastrate, Kanäle, Länge. Encoder/Lame*: Encoder-Version und Einstellungen aus dem
    # ersten (stummen) MP3-Frame (Xing/LAME), bleibt bewusst (PLAN.md Abschnitt 5.3)
    "MPEG": {"MPEGAudioVersion", "AudioLayer", "AudioBitrate", "SampleRate", "ChannelMode", "ModeExtension",
             "MSStereo", "IntensityStereo", "CopyrightFlag", "OriginalMedia", "Emphasis", "VBRFrames", "VBRBytes",
             "VBRScale", "Encoder", "LameVBRQuality", "LameQuality", "LameMethod", "LameLowPassFilter",
             "LameBitrate", "LameStereoMode"},
    "AAC": {"ProfileType", "SampleRate", "Channels", "Encoder"},  # Encoder: Kennung im Füll-Element wie bei MP3
    "FLAC": {"BlockSizeMin", "BlockSizeMax", "FrameSizeMin", "FrameSizeMax", "SampleRate", "Channels",
             "BitsPerSample", "TotalSamples", "MD5Signature", "SeekTable"},
    "Opus": {"OpusVersion", "AudioChannels", "SampleRate", "OutputGain"},
    "Vorbis": {"VorbisVersion", "AudioChannels", "SampleRate", "NominalBitrate", "MaximumBitrate",
               "MinimumBitrate"},
    "GIF": {"GIFVersion", "ImageWidth", "ImageHeight", "HasColorMap", "ColorResolutionDepth", "BitsPerPixel",
            "BackgroundColor", "AnimationIterations", "TransparentColor", "FrameCount", "Duration", "PixelAspectRatio"},
    "QuickTime": {"MajorBrand", "MinorVersion", "CompatibleBrands", "HandlerType", "ImageSpatialExtent",
                  "ImagePixelDepth", "Rotation", "MediaDataSize", "MediaDataOffset", "MediaData", "ColorProfiles",
                  "ColorPrimaries", "TransferCharacteristics", "MatrixCoefficients", "VideoFullRangeFlag",
                  "AuxiliaryImageType", "ImageRotation", "ImageMirror", "PrimaryItemReference",
                  "HEVCConfigurationVersion", "GeneralProfileSpace", "GeneralTierFlag", "GeneralProfileIDC",
                  "GenProfileCompatibilityFlags", "ConstraintIndicatorFlags", "GeneralLevelIDC",
                  "MinSpatialSegmentationIDC", "ParallelismType", "ChromaFormat", "BitDepthLuma", "BitDepthChroma",
                  "AverageFrameRate", "ConstantFrameRate", "NumTemporalLayers", "TemporalIDNested",
                  "AV1ConfigurationVersion", "SeqProfile", "SeqLevelIdx0", "SeqTier0", "HighBitDepth", "TwelveBit",
                  "ChromaSamplePosition", "InitialDelaySamples", "PixelAspectRatio", "CleanAperture",
                  # MP4/M4A-Filmkopf (mvhd, M3a2); Zeiten nur als 0 (_MUST_BE_EMPTY)
                  "MovieHeaderVersion", "CreateDate", "ModifyDate", "TimeScale", "Duration", "PreferredRate",
                  "PreferredVolume", "MatrixStructure", "PreviewTime", "PreviewDuration", "PosterTime",
                  "SelectionTime", "SelectionDuration", "CurrentTime", "NextTrackID",
                  # Objekt-Beschreibung (iods, MPEG-4-Profile), Bitrate/Halbbilder/Ausschnitt bei HEIF
                  "InitialObjectDescriptor", "AudioProfile", "VideoProfile", "GraphicsProfile", "ODProfileLevel",
                  "SceneProfileLevel", "BufferSize", "MaxBitrate", "AverageBitrate", "MaxContentLightLevel",
                  "MaxFrameAverageLightLevel", "CleanApertureDimensions", "EncodedPixelsDimensions",
                  # TB1d: HDR-Helligkeit im HEIF (clli; iPhone-Bildschirmfotos)
                  "MaxPicAverageLightLevel",
                  # HEIF: Handler-Name nur leer (_MUST_BE_EMPTY); Füllkasten, dessen Inhalt ``heif.blank_names`` nullt
                  "HandlerDescription", "Free",
                  # Fragmentierte MP4 (M3b3): Fragment-Vorgaben (mvex), Segment-Marken (styp), Segment- und
                  # Sprungindex (sidx, mfra), Fragment-Tabellen (Nummer, Spurkopf, Startzeit in Medienzeit, Samples);
                  # ``mp4frag`` behält darin nur Positivlisten-Kästen
                  "Unknown_mvex", "Unknown_styp", "Unknown_sidx", "Unknown_mfra", "MovieFragmentSequence",
                  "Unknown_tfhd", "Unknown_tfdt", "Unknown_trun", "Unknown_sbgp", "Unknown_sgpd", "Unknown_subs",
                  "Unknown_sdtp"},
    # MP4/M4A-Spuren (ExifTool-Gruppen Track1, Track2 …): Spurkopf, Kodierung, Sample-Tabellen
    "Track": {"TrackHeaderVersion", "TrackCreateDate", "TrackModifyDate", "TrackID", "TrackDuration", "TrackLayer",
              "TrackVolume", "MatrixStructure", "ImageWidth", "ImageHeight", "MediaHeaderVersion", "MediaCreateDate",
              "MediaModifyDate", "MediaTimeScale", "MediaDuration", "MediaLanguageCode", "HandlerType",
              "GraphicsMode", "OpColor", "Balance", "CompressorID", "SourceImageWidth", "SourceImageHeight",
              "XResolution", "YResolution", "BitDepth", "VideoFrameRate", "AVCConfiguration", "HEVCConfiguration",
              "AudioFormat", "AudioChannels", "AudioBitsPerSample", "AudioSampleRate", "Unknown_edts",
              "Unknown_esds", "TimeToSampleTable", "SampleToChunk", "SampleSizes", "ChunkOffset", "ChunkOffset64",
              "SyncSampleTable", "CompositionTimeToSample", "SampleGroupDescription", "SampleToGroup",
              "IdependentAndDisposableSamples", "PixelAspectRatio", "ColorRepresentation", "CleanAperture",
              # Video (M3b1): QuickTime-Handlerklasse, Datenverweis „in dieser Datei“ (alis ohne Pfad), Codec-Name
              # aus dem Sample-Eintrag (wie die Encoder-Version bei MP3), Farbraum, HEVC-/AV1-Konfiguration
              "HandlerClass", "Unknown_alis", "CompressorName", "ColorProfiles", "ColorPrimaries",
              "TransferCharacteristics", "MatrixCoefficients", "VideoFullRangeFlag", "HEVCConfigurationVersion",
              "GeneralProfileSpace", "GeneralTierFlag", "GeneralProfileIDC", "GenProfileCompatibilityFlags",
              "ConstraintIndicatorFlags", "GeneralLevelIDC", "MinSpatialSegmentationIDC", "ParallelismType",
              "ChromaFormat", "BitDepthLuma", "BitDepthChroma", "AverageFrameRate", "ConstantFrameRate",
              "NumTemporalLayers", "TemporalIDNested", "AV1ConfigurationVersion", "SeqProfile", "SeqLevelIdx0",
              "SeqTier0", "HighBitDepth", "TwelveBit", "ChromaSamplePosition", "InitialDelaySamples",
              # Bildfolgen in HEIF/AVIF (TB1b): Codec-Kennung und Codec-/Farbangaben des Sample-Eintrags
              "OtherFormat", "Unknown_av1C", "Unknown_ccst", "Unknown_hvcC", "Unknown_pasp", "Unknown_btrt",
              "Unknown_fiel", "Unknown_auxl", "Unknown_auxi",
              # Matroska/WebM-Spuren (M3b2): Nummer, zufällige Kennung, Art, Codec, Sprache, Bild- und Tonaufbau,
              # Kompression/Verschlüsselung der Blöcke; 0x16aa/0x16bb = CodecDelay/SeekPreRoll (Opus)
              "TrackNumber", "TrackUID", "TrackType", "TrackUsed", "TrackDefault", "TrackForced", "TrackLacing",
              "MinCache", "MaxCache", "DefaultDuration", "TrackTimecodeScale", "MaxBlockAdditionID", "TrackLanguage",
              "TrackLanguageIETF", "VideoCodecID", "AudioCodecID", "CodecID", "CodecPrivate", "CodecDecodeAll",
              "TrackOverlay", "VideoScanType", "Stereo3DMode", "CropBottom", "CropTop", "CropLeft", "CropRight",
              "DisplayWidth", "DisplayHeight", "DisplayUnit", "AspectRatioType", "ColorSpace", "Gamma", "FrameRate",
              "OutputAudioSampleRate", "ChannelPositions", "ContentEncodingOrder", "ContentEncodingScope",
              "ContentEncodingType", "ContentCompressionAlgorithm", "ContentCompressionSettings",
              "ContentEncryptionAlgorithm", "ContentEncryptionKeyID", "ProjectionType", "ProjectionPrivate",
              "ProjectionPoseYaw", "ProjectionPosePitch", "ProjectionPoseRoll", "Matroska_0x16aa",
              "Matroska_0x16bb",
              # TB1c (öffentliche Testsammlungen): Bitrate/Puffer (btrt), Halbbild-Reihenfolge (fiel),
              # Bildausschnitt (clap/tapt), Zeitachsen-Abbildung (cslg), Codec-Konfigurationen (vvcC, avcC, dfLa, dOps,
              # glbl), Kanal-Anordnung (chan), Hersteller-Kennung des Encoders (wie CompressorName), 360°-/3D-Angaben
              # (st3d/sv3d; MetadataSource = Programmname wie Encoder), Codec des Originals bei Kopierschutz (frma);
              # Matroska: 0x07e7 = ContentEncAESSettings, 0x15b0 = Colour, 0x13c0 = AlphaMode, 0x3670 = Projection
              "BufferSize", "MaxBitrate", "AverageBitrate", "VideoFieldOrder", "CleanApertureDimensions",
              "ProductionApertureDimensions", "EncodedPixelsDimensions", "CleanApertureWidth", "CleanApertureHeight",
              "CleanApertureOffsetX", "CleanApertureOffsetY", "CompositionToDecodeTimelineMapping", "Unknown_vvcC",
              "Unknown_avcC", "Unknown_dfLa", "Unknown_dOps", "Unknown_glbl", "Unknown_mp4a", "LayoutFlags",
              "AudioChannelTypes", "NumChannelDescriptions", "VendorID", "Stereoscopic3D", "MetadataSource",
              "PoseYawDegrees", "PosePitchDegrees", "PoseRollDegrees", "ProjectionBoundsTop",
              "ProjectionBoundsBottom", "ProjectionBoundsLeft", "ProjectionBoundsRight", "ProjectionType",
              "PurchaseFileFormat", "MaxContentLightLevel", "MaxFrameAverageLightLevel", "Matroska_0x07e7",
              "Matroska_0x15b0", "Matroska_0x13c0", "Matroska_0x3670",
              # TB1c2: kompakte Sample-Größen (stz2); Untertitelspuren (tx3g, QuickTime-Text, WebVTT): Medienkopf,
              # Schriftliste, Zeit und Text des ersten Samples (Untertitel sind Inhalt wie bei Matroska; sieht der
              # Text nach Ort oder Uhrzeit aus, warnt ``mp4boxes``; daraus gelesene GPS-Felder bleiben gemeldet)
              "CompactSampleSizes", "NullMediaHeader", "FontTable", "SampleTime", "SampleDuration", "Text",
              "Unknown_sthd", "GenMediaVersion", "GenFlags", "GenGraphicsMode", "GenOpColor", "GenBalance",
              # ALAC-/AC-3-/E-AC-3-/AC-4-Dekoder-Einstellungen, Füllbits je Sample (padb)
              "Unknown_alac", "Unknown_dac3", "Unknown_dec3", "Unknown_dac4", "SamplePaddingBits",
              # M3b3: VP9-Konfiguration, HDR-Mastering/-Helligkeit (SmDm/CoLL), Dolby-Vision-Konfiguration
              "Unknown_vpcC", "Unknown_SmDm", "Unknown_CoLL", "Unknown_dvcC", "Unknown_dvvC"},
    # Matroska/WebM (M3b2): Dateikopf, Inhaltsverzeichnis (SeekHead), Sprungmarken (Cues; 0x70/0x32 =
    # CueRelativePosition/CueDuration, kennt ExifTool nicht); Info: Zeitbasis und Dauer, Programme nur leer
    "Matroska": {"EBMLVersion", "EBMLReadVersion", "EBMLMaxIDLength", "EBMLMaxSizeLength", "DocType",
                 "DocTypeVersion", "DocTypeReadVersion", "SeekID", "SeekPosition", "CueTime", "CueTrack",
                 "CueClusterPosition", "Matroska_0x0070", "Matroska_0x0032"},
    "Info": {"TimecodeScale", "Duration", "MuxingApp", "WritingApp"},
    # HEIF: idat enthält Bilddaten (z. B. Kachel-Beschreibung); EXIF/XMP darin leert ``heif.blank_metadata``
    "Meta": {"PrimaryItemReference", "Unknown_idat", "MetaImageSize"},
    "ICC-header": {"ProfileCMMType", "ProfileVersion", "ProfileClass", "ColorSpaceData", "ProfileConnectionSpace",
                   "ProfileDateTime", "ProfileFileSignature", "PrimaryPlatform", "CMMFlags", "DeviceManufacturer",
                   "DeviceModel", "DeviceAttributes", "RenderingIntent", "ConnectionSpaceIlluminant",
                   "ProfileCreator", "ProfileID"},
    "ICC_Profile": {"ProfileDescription", "ProfileCopyright", "MediaWhitePoint", "MediaBlackPoint",
                    "RedMatrixColumn", "GreenMatrixColumn", "BlueMatrixColumn", "RedTRC", "GreenTRC", "BlueTRC",
                    "GrayTRC", "ChromaticAdaptation", "Chromaticity", "Luminance", "MeasurementObserver",
                    "MeasurementBacking", "MeasurementGeometry", "MeasurementFlare", "MeasurementIlluminant",
                    "Technology", "ViewingCondDesc", "ViewingCondIlluminant", "ViewingCondSurround",
                    "ViewingCondIlluminantType", "AToB0", "AToB1", "AToB2", "BToA0", "BToA1", "BToA2", "Gamut",
                    "ColorantTable", "ColorantTableOut", "ColorantOrder"},
    # PDF: Aufbau und Sprache (für Bildschirmleser). Eingebettete Bilder prüft ``handlers/pdf.py`` selbst; hätten sie
    # noch Metadaten, läse ExifTool sie (``-ee``) in eigenen Gruppen
    "PDF": {"PDFVersion", "Linearized", "PageCount", "Language", "HasXFA", "TaggedPDF", "PageLayout", "PageMode",
            "EmbeddedImageColorSpace", "EmbeddedImageFilter", "EmbeddedImageWidth", "EmbeddedImageHeight",
            "EmbeddedImage"},
    # Office/OpenDocument (M4/M5a): Kopf des ersten ZIP-Eintrags; die Zeit nur als fester Wert (_EXACT). Eigenschaften
    # des Dokuments stünden in den Gruppen XML, XMP-dc usw. und werden gemeldet
    "ZIP": {"ZipRequiredVersion", "ZipBitFlag", "ZipCompression", "ZipCRC", "ZipCompressedSize",
            "ZipUncompressedSize", "ZipFileName"},
    "Jpeg2000": {"MajorBrand", "MinorVersion", "CompatibleBrands", "ImageHeight", "ImageWidth", "NumberOfComponents",
                 "BitsPerComponent", "Compression", "ColorSpecMethod", "ColorSpecPrecedence", "ColorSpecApproximation",
                 "ColorSpace", "CaptureXResolution", "CaptureYResolution", "CaptureXResolutionUnit",
                 "CaptureYResolutionUnit", "DisplayXResolution", "DisplayYResolution", "DisplayXResolutionUnit",
                 "DisplayYResolutionUnit"},
}
# Mehrsprachige Profilbeschreibungen und Apples Kurven-Duplikate (ICC_Profile_Aarg …)
_ALLOWED_RE = {"ICC_Profile": re.compile(r"^(ProfileDescriptionML(-\w\w-\w\w)?|ICC_Profile_Aa[rgb]g)$"),
               # ExifTools Lesart des Untertiteltextes (tx3g), wie „Text“ Inhalt
               "Track": re.compile(r"^QuickTime_tx3g_0x[0-9a-f]+$")}

# Header-Felder, die nur leer/Null harmlos sind (sonst nennen sie das Gerät)
_MUST_BE_EMPTY = {"ICC-header:DeviceManufacturer", "ICC-header:DeviceModel", "Vorbis:Vendor",
                  "QuickTime:CreateDate", "QuickTime:ModifyDate", "Track:TrackCreateDate", "Track:TrackModifyDate",
                  "Track:MediaCreateDate", "Track:MediaModifyDate", "Info:MuxingApp", "Info:WritingApp",
                  "QuickTime:HandlerDescription", "QuickTime:Unknown_free"}
_EMPTY = {"", "0", "none", "None", "0000:00:00 00:00:00"}
# nur in kurzer Form harmlos: ``colr`` vom Typ ``nclx`` (11 Bytes); ein langes ``colr`` ist ein ICC-Profil
_SMALL_BINARY = {"Track:Unknown_colr": 32}
# nur mit genau diesem Wert harmlos: WebVTT-Kopf (vttC) ist sonst freier Text
_EXACT = {"Track:Unknown_vttC": {"WEBVTT"}, "ZIP:ZipModifyDate": {"1980:01:01 00:00:00"}}


def _tag(key: str) -> tuple[str, str]:
    group, _, tag = key.partition(":")
    if re.fullmatch(r"Track\d+", group):
        group = "Track"  # MP4-Spuren
    elif m := re.fullmatch(r"(ICC[-_][A-Za-z]+)\d+", group):
        group = m.group(1)  # zweites, drittes … Farbprofil (ICC-header2, ICC_Profile2)
    return group, tag.split(" (")[0]  # "Tag (2)" bei doppelten Einträgen


def unexpected(meta: dict) -> dict[str, str]:
    """Einträge der ExifTool-Ausgabe (``-G1``), die nach dem Bereinigen nicht da sein sollten."""
    out: dict[str, str] = {}
    for key, value in meta.items():
        group, tag = _tag(key)
        if not tag or group in _FREE_GROUPS:
            continue
        text = value if isinstance(value, str) else str(value)
        if f"{group}:{tag}" in _SMALL_BINARY:
            m = re.search(r"Binary data (\d+) bytes", text)
            if not (m and int(m.group(1)) <= _SMALL_BINARY[f"{group}:{tag}"]):
                out[key] = text[:200]
            continue
        if f"{group}:{tag}" in _EXACT:
            if text.strip() not in _EXACT[f"{group}:{tag}"]:
                out[key] = text[:200]
            continue
        if f"{group}:{tag}" in _MUST_BE_EMPTY:
            if text.strip() not in _EMPTY:
                out[key] = text
            continue
        if tag in _ALLOWED.get(group, ()) or (group in _ALLOWED_RE and _ALLOWED_RE[group].match(tag)):
            continue
        if group == "ExifTool" or tag in ("Warning", "Error"):
            continue
        out[key] = text[:200]
    return out


# Gruppen, die nur Container, Kodierung und Bildaufbau beschreiben (im Bericht unter „Übrig“ ausgeblendet)
_TECHNICAL = {"File", "JFIF", "Adobe", "PNG", "PNG-cICP", "PNG-pHYs", "RIFF", "GIF", "QuickTime", "Meta",
              "MPEG", "AAC", "FLAC", "Opus", "Vorbis", "Track", "Matroska", "Info", "PDF", "Jpeg2000", "ZIP"}


def is_technical(key: str) -> bool:
    """Erlaubt und rein technisch (Bildgröße, Codec …) – ohne Aussagekraft für den Bericht."""
    group, tag = _tag(key)
    return group in _FREE_GROUPS or (group in _TECHNICAL and tag in _ALLOWED.get(group, ()))


# Eingebettete Dateien: ExifTool liest nicht hinein, ihr Inhalt (z. B. GPS im Video eines Motion Photos) bleibt
# ungeprüft → im Bericht deutlich warnen statt nur „bitte prüfen“
_EMBEDDED_RE = re.compile(r"^(MotionPhotoVideo|EmbeddedVideo\w*|EmbeddedImage\w*|EmbeddedFile\w*|PreviewImage|"
                          r"ThumbnailImage|OtherImage|JpgFromRaw|PreviewTIFF|ThumbnailTIFF|MPImage\d*|"
                          r"DepthMap\w*|GainMapImage|HDRGainMap\w*|Attachment\w*|FileData|CoverArt|Picture)$")


def embedded(keys) -> list[str]:
    """Die Einträge aus ``unexpected``, die eine ganze eingebettete Datei sind."""
    return [k for k in keys if _EMBEDDED_RE.match(_tag(k)[1])]
