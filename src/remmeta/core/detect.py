"""Dateityp per Inhalt erkennen (Magic Bytes), nicht per Endung.

Gemeinsam genutzt von „Anzeigen“ und „Bereinigen“. ZIP-basierte Formate werden über ihren Inhalt
unterschieden (``[Content_Types].xml`` bei OOXML, ``mimetype`` bei ODF/EPUB usw.).
"""

from __future__ import annotations

import lzma
import os
import re
import struct
import unicodedata
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path

HEAD_SIZE = 8192


@dataclass(frozen=True)
class FileKind:
    kind: str  # kurzer Schlüssel, z. B. "jpeg", "docx", "unknown"
    family: str  # image, raw, video, audio, pdf, office, odf, ebook, archive, text, code, executable, apple, data, unknown
    label: str  # deutsche Bezeichnung
    mime: str = "application/octet-stream"
    extensions: tuple[str, ...] = ()  # übliche Endungen ohne Punkt, erste = Standard

    def extension_matches(self, path: str | os.PathLike[str]) -> bool | None:
        """True/False, ob die Endung passt; None, wenn sich das nicht sagen lässt."""
        if not self.extensions:
            return None
        ext = Path(path).suffix.lower().lstrip(".")
        return ext in self.extensions


def _k(kind, family, label, mime="application/octet-stream", *exts) -> FileKind:
    return FileKind(kind, family, label, mime, tuple(exts))


# Abschnittskopf von INI/TOML („[project]“, „[tool.poetry]“): kein JSON-Array
_INI_SECTION = re.compile(r"\[\[?[\w.\- \"]+\]\]?[ \t]*\r?\n")

K: dict[str, FileKind] = {k.kind: k for k in [
    # Bilder
    _k("jpeg", "image", "JPEG-Bild", "image/jpeg", "jpg", "jpeg", "jpe", "jfif"),
    _k("png", "image", "PNG-Bild", "image/png", "png"),
    _k("gif", "image", "GIF-Bild", "image/gif", "gif"),
    _k("webp", "image", "WebP-Bild", "image/webp", "webp"),
    _k("tiff", "image", "TIFF-Bild", "image/tiff", "tif", "tiff"),
    _k("bmp", "image", "BMP-Bild", "image/bmp", "bmp", "dib"),
    _k("ico", "image", "Windows-Symbol (ICO)", "image/x-icon", "ico", "cur"),
    _k("psd", "image", "Photoshop-Datei (PSD)", "image/vnd.adobe.photoshop", "psd", "psb"),
    _k("heic", "image", "HEIC/HEIF-Bild", "image/heic", "heic", "heif", "hif"),
    _k("avif", "image", "AVIF-Bild", "image/avif", "avif"),
    _k("jxl", "image", "JPEG-XL-Bild", "image/jxl", "jxl"),
    _k("svg", "image", "SVG-Vektorgrafik", "image/svg+xml", "svg", "svgz"),
    _k("exr", "image", "OpenEXR-Bild", "image/x-exr", "exr"),
    _k("hdr", "image", "Radiance-HDR-Bild", "image/vnd.radiance", "hdr", "pic"),
    _k("icns", "apple", "macOS-Symbol (ICNS)", "image/x-icns", "icns"),
    # RAW (TIFF-basiert, Unterscheidung über Endung)
    _k("raw", "raw", "Kamera-RAW", "image/x-raw", "dng", "cr2", "nef", "nrw", "arw", "srf", "sr2", "orf", "rw2",
       "raf", "pef", "srw", "3fr", "erf", "kdc", "mos", "iiq", "rwl", "x3f"),
    _k("cr3", "raw", "Canon-RAW (CR3)", "image/x-canon-cr3", "cr3"),
    # Video
    _k("mp4", "video", "MP4-Video", "video/mp4", "mp4", "m4v", "m4p"),
    _k("mov", "video", "QuickTime-Video (MOV)", "video/quicktime", "mov", "qt"),
    _k("3gp", "video", "3GP-Video", "video/3gpp", "3gp", "3g2"),
    _k("mkv", "video", "Matroska-Video (MKV)", "video/x-matroska", "mkv", "mka", "mks", "mk3d"),
    _k("webm", "video", "WebM-Video", "video/webm", "webm"),
    _k("avi", "video", "AVI-Video", "video/x-msvideo", "avi"),
    _k("asf", "video", "Windows-Media-Datei (ASF/WMV/WMA)", "video/x-ms-asf", "wmv", "wma", "asf"),
    _k("flv", "video", "Flash-Video (FLV)", "video/x-flv", "flv"),
    _k("mpegts", "video", "MPEG-Transportstrom", "video/mp2t", "ts", "mts", "m2ts", "m2t"),
    _k("mpegps", "video", "MPEG-Programmstrom", "video/mpeg", "mpg", "mpeg", "vob"),
    # Audio
    _k("mp3", "audio", "MP3-Audio", "audio/mpeg", "mp3"),
    _k("aac", "audio", "AAC-Audio (ADTS)", "audio/aac", "aac"),
    _k("m4a", "audio", "MPEG-4-Audio (M4A)", "audio/mp4", "m4a", "m4b", "m4r"),
    _k("flac", "audio", "FLAC-Audio", "audio/flac", "flac"),
    _k("wav", "audio", "WAV-Audio", "audio/wav", "wav", "bwf"),
    _k("aiff", "audio", "AIFF-Audio", "audio/aiff", "aif", "aiff", "aifc"),
    _k("ogg", "audio", "Ogg-Datei (Vorbis/Opus)", "audio/ogg", "ogg", "oga", "opus", "ogv", "spx"),
    _k("midi", "audio", "MIDI-Datei", "audio/midi", "mid", "midi"),
    _k("amr", "audio", "AMR-Audio", "audio/amr", "amr"),
    _k("caf", "audio", "Core-Audio-Datei (CAF)", "audio/x-caf", "caf"),
    _k("ape", "audio", "Monkey's Audio (APE)", "audio/x-ape", "ape"),
    _k("wavpack", "audio", "WavPack-Audio", "audio/x-wavpack", "wv"),
    # Dokumente
    _k("pdf", "pdf", "PDF-Dokument", "application/pdf", "pdf"),
    _k("postscript", "pdf", "PostScript", "application/postscript", "ps", "eps"),
    _k("docx", "office", "Word-Dokument (DOCX)",
       "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx", "dotx"),
    _k("docm", "office", "Word-Dokument mit Makros (DOCM)", "application/vnd.ms-word.document.macroEnabled.12",
       "docm", "dotm"),
    _k("xlsx", "office", "Excel-Arbeitsmappe (XLSX)",
       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx", "xltx"),
    _k("xlsm", "office", "Excel-Arbeitsmappe mit Makros (XLSM)", "application/vnd.ms-excel.sheet.macroEnabled.12",
       "xlsm", "xltm", "xlam"),
    _k("pptx", "office", "PowerPoint-Präsentation (PPTX)",
       "application/vnd.openxmlformats-officedocument.presentationml.presentation", "pptx", "potx", "ppsx"),
    _k("pptm", "office", "PowerPoint-Präsentation mit Makros (PPTM)",
       "application/vnd.ms-powerpoint.presentation.macroEnabled.12", "pptm", "potm", "ppsm"),
    _k("vsdx", "office", "Visio-Zeichnung (VSDX)", "application/vnd.ms-visio.drawing", "vsdx", "vsdm"),
    _k("ooxml", "office", "Office-Open-XML-Datei", "application/zip"),
    _k("ole", "office", "OLE-Verbunddatei (DOC/XLS/PPT/MSG …)", "application/x-ole-storage",
       "doc", "xls", "ppt", "msg", "dot", "xlt", "pot", "pps", "vsd", "pub", "msi", "thumbs.db", "bin"),
    _k("rtf", "office", "RTF-Dokument", "application/rtf", "rtf"),
    _k("odt", "odf", "OpenDocument-Text (ODT)", "application/vnd.oasis.opendocument.text", "odt", "ott"),
    _k("ods", "odf", "OpenDocument-Tabelle (ODS)", "application/vnd.oasis.opendocument.spreadsheet", "ods", "ots"),
    _k("odp", "odf", "OpenDocument-Präsentation (ODP)", "application/vnd.oasis.opendocument.presentation",
       "odp", "otp"),
    _k("odg", "odf", "OpenDocument-Zeichnung (ODG)", "application/vnd.oasis.opendocument.graphics", "odg", "otg"),
    _k("odf", "odf", "OpenDocument-Datei", "application/vnd.oasis.opendocument", "odb", "odf", "odc", "odm"),
    _k("epub", "ebook", "EPUB-E-Book", "application/epub+zip", "epub"),
    _k("mobi", "ebook", "Kindle/Mobipocket-E-Book (MOBI/AZW)", "application/x-mobipocket-ebook",
       "mobi", "azw", "azw3", "prc"),
    _k("pdb", "ebook", "Palm-E-Book (PalmDOC)", "application/vnd.palm", "pdb"),
    _k("kfx", "ebook", "Kindle-E-Book (KFX oder Topaz)", "application/octet-stream",
       "kfx", "azw", "azw8", "tpz", "azw1"),
    _k("iwork", "apple", "Apple-iWork-Dokument (Pages/Numbers/Keynote)", "application/zip",
       "pages", "numbers", "key"),
    # Archive
    _k("zip", "archive", "ZIP-Archiv", "application/zip", "zip"),
    _k("jar", "archive", "Java-Archiv (JAR)", "application/java-archive", "jar", "war", "ear"),
    _k("apk", "archive", "Android-App (APK)", "application/vnd.android.package-archive", "apk", "aab"),
    _k("ipa", "archive", "iOS-App (IPA)", "application/octet-stream", "ipa"),
    _k("rar", "archive", "RAR-Archiv", "application/vnd.rar", "rar"),
    _k("7z", "archive", "7-Zip-Archiv", "application/x-7z-compressed", "7z"),
    _k("gzip", "archive", "gzip-komprimiert", "application/gzip", "gz", "tgz"),
    _k("bzip2", "archive", "bzip2-komprimiert", "application/x-bzip2", "bz2", "tbz2"),
    _k("xz", "archive", "xz-komprimiert", "application/x-xz", "xz", "txz"),
    _k("zstd", "archive", "Zstandard-komprimiert", "application/zstd", "zst"),
    _k("tar", "archive", "TAR-Archiv", "application/x-tar", "tar"),
    _k("cab", "archive", "Windows-Cabinet (CAB)", "application/vnd.ms-cab-compressed", "cab"),
    _k("iso", "archive", "CD/DVD-Abbild (ISO)", "application/x-iso9660-image", "iso"),
    _k("dmg", "apple", "macOS-Disk-Image (DMG)", "application/x-apple-diskimage", "dmg"),
    # Programme
    _k("pe", "executable", "Windows-Programm/Bibliothek (PE)", "application/vnd.microsoft.portable-executable",
       "exe", "dll", "sys", "scr", "ocx", "cpl", "efi", "pyd"),
    _k("elf", "executable", "ELF-Programm (Linux/Unix)", "application/x-elf", "so", "o", "elf", "bin"),
    _k("macho", "executable", "Mach-O-Programm (macOS)", "application/x-mach-binary", "dylib", "bundle"),
    _k("java_class", "executable", "Java-Klasse", "application/java-vm", "class"),
    _k("wasm", "executable", "WebAssembly", "application/wasm", "wasm"),
    _k("pyc", "executable", "Python-Bytecode", "application/x-python-code", "pyc", "pyo"),
    # Apple
    _k("plist", "apple", "Property List (plist)", "application/x-plist", "plist", "aae", "webloc", "strings"),
    _k("ds_store", "apple", ".DS_Store (Finder-Ordnerdaten)", "application/octet-stream", "ds_store"),
    _k("appledouble", "apple", "AppleDouble-Datei (._)", "application/applefile"),
    _k("bookmark", "apple", "macOS-Lesezeichen/Alias", "application/octet-stream", "bookmark", "alias"),
    # Sonstige
    _k("sqlite", "data", "SQLite-Datenbank", "application/vnd.sqlite3", "sqlite", "db", "sqlite3", "db3"),
    _k("sqlite_wal", "data", "SQLite-WAL-Datei", "application/octet-stream"),
    _k("sqlite_journal", "data", "SQLite-Rollback-Journal", "application/octet-stream"),
    _k("sqlite_shm", "data", "SQLite-WAL-Index (-shm)", "application/octet-stream"),
    _k("lnk", "data", "Windows-Verknüpfung (LNK)", "application/x-ms-shortcut", "lnk"),
    _k("url_shortcut", "data", "Internetverknüpfung (URL)", "application/x-mswinurl", "url", "website"),
    _k("ttf", "data", "Schrift (TrueType)", "font/ttf", "ttf", "ttc"),
    _k("otf", "data", "Schrift (OpenType/CFF)", "font/otf", "otf"),
    _k("woff", "data", "Web-Schrift (WOFF)", "font/woff", "woff"),
    _k("woff2", "data", "Web-Schrift (WOFF2)", "font/woff2", "woff2"),
    _k("torrent", "data", "Torrent-Datei", "application/x-bittorrent", "torrent"),
    _k("gpx", "text", "GPS-Daten (GPX)", "application/gpx+xml", "gpx"),
    _k("kml", "text", "Google-Earth-Daten (KML)", "application/vnd.google-earth.kml+xml", "kml"),
    _k("kmz", "archive", "Google-Earth-Daten, gepackt (KMZ)", "application/vnd.google-earth.kmz", "kmz"),
    _k("geojson", "text", "Geodaten (GeoJSON)", "application/geo+json", "geojson", "geojsonl", "geojsons", "topojson",
       "umap"),
    _k("pem", "data", "Zertifikat/Schlüssel (PEM)", "application/x-pem-file", "pem", "crt", "cer", "key", "asc", "csr",
       "crl", "pub", "p7b", "p7c", "rev", "sig"),
    _k("der", "data", "Zertifikat/Schlüssel (DER)", "application/pkix-cert", "cer", "crt", "der", "csr", "crl", "p7b",
       "p7c", "p7s", "p7m", "spc", "p8", "pk8", "key"),
    _k("pkcs12", "data", "Zertifikatsspeicher (PKCS#12)", "application/x-pkcs12", "p12", "pfx"),
    _k("jks", "data", "Java-Schlüsselspeicher (JKS)", "application/x-java-keystore", "jks", "keystore", "jceks"),
    _k("pgp", "data", "PGP-Schlüssel/-Daten", "application/pgp-keys", "gpg", "pgp", "sig", "key", "kbx"),
    _k("ssh_keys", "text", "SSH-Schlüssel (öffentlich)", "text/plain", "pub"),
    _k("ppk", "text", "PuTTY-Schlüssel", "application/octet-stream", "ppk"),
    _k("stl", "data", "3D-Modell (STL)", "model/stl", "stl"),
    _k("obj3d", "text", "3D-Modell (Wavefront OBJ)", "model/obj", "obj"),
    _k("mtl", "text", "Materialdatei (MTL)", "model/mtl", "mtl"),
    _k("gltf", "data", "3D-Modell (glTF)", "model/gltf+json", "gltf"),
    _k("ply", "data", "3D-Modell (PLY)", "application/octet-stream", "ply"),
    _k("dae", "text", "3D-Modell (COLLADA)", "model/vnd.collada+xml", "dae"),
    _k("step", "text", "CAD-Modell (STEP)", "model/step", "step", "stp", "p21", "ifc"),
    _k("dxf", "text", "CAD-Zeichnung (DXF)", "image/vnd.dxf", "dxf"),
    _k("3mf", "archive", "3D-Druck-Modell (3MF)", "model/3mf", "3mf"),
    _k("chm", "data", "Windows-Hilfe (CHM)", "application/vnd.ms-htmlhelp", "chm"),
    _k("glb", "data", "3D-Modell (glTF binär)", "model/gltf-binary", "glb"),
    _k("blend", "data", "Blender-Datei", "application/x-blender", "blend"),
    _k("fbx", "data", "3D-Modell (FBX)", "application/octet-stream", "fbx"),
    _k("dwg", "data", "AutoCAD-Zeichnung (DWG)", "image/vnd.dwg", "dwg"),
    _k("djvu", "data", "DjVu-Dokument", "image/vnd.djvu", "djvu", "djv"),
    _k("email", "data", "E-Mail (EML)", "message/rfc822", "eml"),
    _k("mbox", "data", "Mail-Postfach (mbox)", "application/mbox", "mbox"),
    # Text
    _k("xml", "text", "XML-Datei", "application/xml", "xml", "rels", "xsd", "xsl", "opf", "ncx"),
    _k("html", "text", "HTML-Datei", "text/html", "html", "htm", "xhtml"),
    _k("json", "text", "JSON-Datei", "application/json", "json", "ipynb", "map", "jsonl"),
    _k("text", "text", "Textdatei", "text/plain"),
    _k("empty", "unknown", "Leere Datei", "application/x-empty"),
    _k("unknown", "unknown", "Unbekannter Dateityp"),
]}


def _isobmff(head: bytes, ext: str) -> FileKind | None:
    if len(head) < 12 or head[4:8] != b"ftyp":
        # QuickTime ohne ftyp beginnt oft direkt mit moov/mdat/wide/free
        if len(head) >= 8 and head[4:8] in (b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot"):
            return K["mov"]
        # Teilstück eines DASH-/CMAF-Streams (Segment ohne ftyp/moov); mp4frag meldet es verständlich
        if len(head) >= 8 and head[4:8] in (b"styp", b"sidx", b"moof"):
            return K["mp4"]
        return None
    major = head[8:12]
    size = struct.unpack(">I", head[:4])[0]
    brands = {major} | {head[i:i + 4] for i in range(16, min(size, len(head)) - 3, 4)}
    if major in (b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1", b"heif") \
            and b"avif" not in brands:
        return K["heic"]
    if major in (b"avif", b"avis") or b"avif" in brands:
        return K["avif"]
    if major == b"crx ":
        return K["cr3"]
    if major == b"qt  ":
        return K["mov"]
    if major.startswith(b"3g"):
        return K["3gp"]
    if major in (b"M4A ", b"M4B ", b"M4P "):
        return K["m4a"]
    if major == b"jxl ":
        return K["jxl"]
    if ext in ("m4a", "m4b", "m4r"):
        return K["m4a"]
    return K["mp4"]


def _zip_part(zf: zipfile.ZipFile, name: str) -> bytes:
    """Anfang eines Eintrags; leer, wenn er beschädigt ist (dann entscheiden die Namen der übrigen)."""
    try:
        with zf.open(name) as fh:
            return fh.read(200_000)
    except (zipfile.BadZipFile, OSError, KeyError, RuntimeError, ValueError, NotImplementedError, EOFError, zlib.error,
            lzma.LZMAError, struct.error):
        return b""


def _zip_kind(path: Path, ext: str) -> FileKind:
    try:
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            name_set = set(names)
            if "mimetype" in name_set:
                mt = _zip_part(zf, "mimetype")[:200].decode("ascii", "replace").strip()
                if mt == "application/epub+zip":
                    return K["epub"]
                for key in ("odt", "ods", "odp", "odg"):
                    if mt == K[key].mime or mt == K[key].mime + "-template":
                        return K[key]
                if mt.startswith("application/vnd.oasis.opendocument"):
                    return K["odf"]
            if ("META-INF/container.xml" in name_set or ext == "epub") and \
                    any(n.lower().endswith(".opf") for n in names):
                return K["epub"]  # EPUB ohne (gültigen) mimetype-Eintrag, z. B. mit einem ZIP-Programm neu gepackt
            if any(n.lower() == "3d/3dmodel.model" for n in names):
                return K["3mf"]
            if "[Content_Types].xml" in name_set:
                ct = _zip_part(zf, "[Content_Types].xml")
                macro = b"macroEnabled" in ct
                if "word/document.xml" in name_set or any(n.startswith("word/") for n in names):
                    return K["docm" if macro else "docx"]
                if any(n.startswith("xl/") for n in names):
                    return K["xlsm" if macro else "xlsx"]
                if any(n.startswith("ppt/") for n in names):
                    return K["pptm" if macro else "pptx"]
                if any(n.startswith("visio/") for n in names):
                    return K["vsdx"]
                return K["ooxml"]
            if any(n.startswith("Index/") and n.endswith(".iwa") for n in names) or \
                    "Index.zip" in name_set:
                return K["iwork"]
            if any(n.lower().endswith(".kml") for n in names) and (ext == "kmz" or "doc.kml" in name_set):
                return K["kmz"]
            if "AndroidManifest.xml" in name_set:
                return K["apk"]
            if any(n.startswith("Payload/") and ".app/" in n for n in names):
                return K["ipa"]
            if "META-INF/MANIFEST.MF" in name_set and (ext in K["jar"].extensions or
                                                       any(n.endswith(".class") for n in names)):
                return K["jar"]
    except (zipfile.BadZipFile, OSError, KeyError, RuntimeError, ValueError, NotImplementedError, struct.error):
        pass  # Inhaltsverzeichnis unlesbar: bleibt „ZIP“, der ZIP-Leser meldet den Schaden
    return K["zip"]


_CRYPTO_EXT = {"cer", "crt", "der", "csr", "crl", "p7b", "p7c", "p7s", "p7m", "spc", "p8", "pk8", "key", "p12", "pfx",
               "mobileprovision", "provisionprofile"}
_PKCS7_OID = b"\x06\x09\x2a\x86\x48\x86\xf7\x0d\x01\x07"
# Öffentliche SSH-Schlüssel, authorized_keys, known_hosts: erste Zeile (ohne Kommentare) enthält Typ und Base64
_SSH_LINE = re.compile(r"(?:#[^\n]*\n\s*)*(?:[^\s#][^\n]{0,2000}?\s)?(?:ssh-(?:rsa|dss|ed25519)|"
                       r"ecdsa-sha2-nistp\d+(?:-cert-v01@openssh\.com)?|sk-[\w-]+@openssh\.com|"
                       r"ssh-[\w-]+-cert-v01@openssh\.com)\s+AAAA[A-Za-z0-9+/]")


def _der_kind(h: bytes, ext: str, size: int) -> FileKind | None:
    """ASN.1/DER-Datei (Zertifikat, Schlüssel, PKCS#7, PKCS#12): Gesamtlänge muss zur Dateigröße passen."""
    if len(h) < 8:
        return None
    b1 = h[1]
    if b1 < 0x80:
        hl, total = 2, 2 + b1
    elif 0x81 <= b1 <= 0x84:
        n = b1 & 0x7F
        hl = 2 + n
        total = hl + int.from_bytes(h[2:hl], "big")
    elif b1 == 0x80:  # BER, unbestimmte Länge (manche PKCS#12/PKCS#7)
        hl, total = 2, None
    else:
        return None
    inner = h[hl:hl + 12]
    if total is not None and total != size:
        return None
    if total is None and ext not in _CRYPTO_EXT:
        return None
    if inner.startswith(b"\x02\x01\x03") and inner[3:4] == b"\x30":
        return K["pkcs12"]
    if inner.startswith(_PKCS7_OID):
        return K["der"]
    if ext in _CRYPTO_EXT and inner[:1] in (b"\x30", b"\x02"):
        return K["der"]
    if inner[:1] == b"\x30" and inner[1:2] in (b"\x81", b"\x82", b"\x83") and size > 200:
        return K["der"]  # Zertifikat/CSR/CRL: SEQUENCE { SEQUENCE {…} …}
    return None


_MAIL_HEADERS = {"to", "cc", "bcc", "from", "subject", "date", "message-id", "mime-version", "content-type",
                 "reply-to", "in-reply-to", "references", "sender", "x-mailer", "user-agent"}


def _mail_head(text: str, ext: str) -> bool:
    """Kopfblock einer Mail ohne die üblichen ersten Zeilen (z. B. ohne „From:“): nur Kopfzeilen bis zur Leerzeile."""
    names: list[str] = []
    for line in text.splitlines()[:60]:
        if not line.strip():
            break
        if line[:1] in " \t":
            continue  # Fortsetzungszeile
        if (m := re.match(r"([A-Za-z][\w-]{0,75}):", line)) is None:
            return False
        names.append(m.group(1).lower())
    known = sum(n in _MAIL_HEADERS for n in set(names))
    return known >= (2 if ext in ("eml", "mbox") else 3) and len(names) >= 2


_PEM_LINE = re.compile(r"^:?-----BEGIN (?:CERTIFICATE|TRUSTED CERTIFICATE|X509 CRL|(?:NEW )?CERTIFICATE REQUEST|"
                       r"(?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY|(?:RSA )?PUBLIC KEY|PKCS7|CMS|"
                       r"PGP (?:PUBLIC KEY BLOCK|PRIVATE KEY BLOCK|SIGNATURE|MESSAGE|SIGNED MESSAGE))-----\s*$", re.M)
_GEOJSON_TYPE = re.compile(r'"type"\s*:\s*"(FeatureCollection|Feature|Point|MultiPoint|LineString|MultiLineString|'
                           r'Polygon|MultiPolygon|GeometryCollection|Topology|umap)"')


def _geojson_head(head: str) -> bool:
    """GeoJSON (auch reine Geometrie ohne Feature), TopoJSON, uMap-Karte: am Typ und den typischen Schlüsseln."""
    m = _GEOJSON_TYPE.search(head)
    if not m:
        return False
    t = m.group(1)
    if t.startswith("Feature"):
        return True
    if t == "Topology":
        return '"arcs"' in head or '"objects"' in head
    if t == "umap":
        return '"layers"' in head or '"uri"' in head
    return '"coordinates"' in head or '"geometries"' in head


def _text_kind(head: bytes, ext: str, complete: bool) -> FileKind | None:
    if not head:
        return None
    if head.startswith((b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff")):
        text = head.decode("utf-8-sig" if head[:1] == b"\xef" else "utf-16", "replace")
    else:
        if b"\x00" in head:
            return None
        try:
            text = head.decode("utf-8")
        except UnicodeDecodeError as e:
            if not complete and e.start >= len(head) - 4:  # am Ende abgeschnittenes Zeichen
                text = head[:e.start].decode("utf-8", "replace")
            else:
                printable = sum(32 <= b < 127 or b in (9, 10, 13) or b >= 160 for b in head)
                if printable / len(head) < 0.95:
                    return None
                text = head.decode("cp1252", "replace")
    stripped = text.lstrip()
    low = stripped[:1000].lower()
    if low.startswith("<?xml") or low.startswith("<!doctype") or low.startswith("<"):
        if "<svg" in low:
            return K["svg"]
        if "<!doctype plist" in low or "<plist" in low:
            return K["plist"]
        if "<html" in low or "<!doctype html" in low:
            return K["html"]
        if re.search(r"<(?:\w+:)?gpx[\s>]", low):
            return K["gpx"]
        if re.search(r"<(?:\w+:)?kml[\s>]", low):
            return K["kml"]
        if "<collada" in low:
            return K["dae"]
        if low.startswith("<?xml") or ext in K["xml"].extensions:
            return K["xml"]
    if stripped[:1] == "{" and (ext in K["geojson"].extensions or _geojson_head(stripped[:4000])):
        return K["geojson"]
    if stripped[:1] in ("{", "[") and ext in K["json"].extensions + ("json",):
        return K["json"]
    if stripped.startswith(("-----BEGIN ", "---- BEGIN SSH2 PUBLIC KEY")):
        return K["pem"]
    if stripped.startswith("PuTTY-User-Key-File-"):
        return K["ppk"]
    if _SSH_LINE.match(stripped[:4000]):
        return K["ssh_keys"]
    if stripped.startswith("ISO-10303-21;"):
        return K["step"]
    if stripped[:5].lower() == "solid" and re.search(r"^\s*facet\s+normal\b", stripped[:4000], re.M | re.I):
        return K["stl"]
    if stripped.startswith("; FBX ") and "project file" in stripped[:200]:
        return K["fbx"]
    if re.match(r"(?:999\s*\n.*\n\s*)?0\s*\r?\n\s*SECTION\s*\r?\n", stripped):
        return K["dxf"]
    if ext == "obj" and re.search(r"^v\s+-?[\d.]", stripped[:HEAD_SIZE], re.M):
        return K["obj3d"]
    if ext == "mtl" or re.match(r"(?:#.*\n\s*)*newmtl\s", stripped):
        return K["mtl"]
    if stripped[:1] == "{" and (ext == "gltf" or re.search(r'"asset"\s*:\s*\{[^}]*"version"\s*:\s*"2', stripped[:4000])):
        return K["gltf"]
    if stripped.startswith("{\\rtf"):
        return K["rtf"]
    if text.startswith("From ") and "\n" in text[:200]:
        return K["mbox"]
    first = stripped[:4000]
    if re.search(r"^\[(?:InternetShortcut|\{000214A0-0000-0000-C000-000000000046\})\]", first, re.I | re.M):
        return K["url_shortcut"]
    if any(first.startswith(h) for h in ("Received:", "Return-Path:", "Delivered-To:", "MIME-Version:")) or \
            ("\nFrom:" in first and "\nSubject:" in first and "\nDate:" in first):
        return K["email"]
    # Kopfzeilen in anderer Reihenfolge (z. B. aus Thunderbird mit „X-Mozilla-Status:“ oben, Gmail-Export)
    if re.match(r"[\w-]{1,76}:", first) and re.search(r"^From:", first, re.M | re.I) and \
            (ext == "eml" or re.search(r"^(?:Date|Subject|Message-ID):", first, re.M | re.I)):
        return K["email"]
    if _mail_head(first, ext):
        return K["email"]
    # PEM-Block hinter Begleittext (Ausgabe von „openssl x509 -text“, Warnungen, gpg-Widerrufszertifikat)
    if (m := _PEM_LINE.search(stripped[:65536])) and \
            (ext in K["pem"].extensions or ext in _CRYPTO_EXT or
             (ext in ("", "txt") and stripped[:m.start()].count("\n") < 40)):
        return K["pem"]
    if stripped[:1] == "{" or (stripped[:1] == "[" and not _INI_SECTION.match(stripped)):
        return K["json"]
    return K["text"]


def _utf16_text(h: bytes) -> bool:
    """UTF-16-LE-Text mit BOM: „FF FE“ plus erstes Zeichen sieht sonst wie ein MPEG-Kopf aus."""
    if h[:2] != b"\xff\xfe" or len(h) < 10:
        return False
    body = h[2:min(len(h), 2050) & ~1]
    text = body.decode("utf-16-le", "replace")
    return sum(c.isprintable() or c in "\t\r\n" or unicodedata.category(c) == "Cf" for c in text) >= 0.95 * len(text)


def detect_bytes(head: bytes, *, ext: str = "", size: int | None = None, tail: bytes = b"") -> FileKind | None:
    """Erkennung nur aus den ersten Bytes (ohne ZIP-Unterscheidung). None = keine Signatur gefunden."""
    h = head
    if h.startswith(b"\xff\xd8\xff"):
        return K["jpeg"]
    if h.startswith(b"\x89PNG\r\n\x1a\n"):
        return K["png"]
    if h[:6] in (b"GIF87a", b"GIF89a"):
        return K["gif"]
    if h[:4] == b"RIFF" and len(h) >= 12:
        return {b"WEBP": K["webp"], b"WAVE": K["wav"], b"AVI ": K["avi"]}.get(h[8:12], K["unknown"])
    if h[:4] in (b"RF64", b"BW64") and h[8:12] == b"WAVE":
        return K["wav"]
    if h[:4] in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
        if h[:4] == b"II*\x00" and h[8:10] == b"CR":
            return K["raw"]
        return K["raw"] if ext in K["raw"].extensions else K["tiff"]
    if h[:4] in (b"IIRO", b"IIU\x00", b"FUJI", b"FOVb") or h[:8] == b"FUJIFILM":
        return K["raw"]
    if (r := _isobmff(h, ext)) is not None:
        return r
    if h[:2] == b"\xff\x0a" or h[:12] == b"\x00\x00\x00\x0cJXL \r\n\x87\n":
        return K["jxl"]
    if h[:4] == b"8BPS":
        return K["psd"]
    if h[:4] == b"icns":
        return K["icns"]
    if h[:4] == b"v/1\x01":
        return K["exr"]
    if h.startswith((b"#?RADIANCE", b"#?RGBE")):
        return K["hdr"]
    if b"%PDF-" in h[:1024]:
        return K["pdf"]
    if h[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"):
        return K["zip"]
    if h[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return K["ole"]
    if h[:5] == b"{\\rtf":
        return K["rtf"]
    if h[:4] == b"\x1a\x45\xdf\xa3":
        return K["webm"] if b"webm" in h[:64] else K["mkv"]
    if h[:3] == b"ID3":
        return K["mp3"]
    if h[:4] == b"fLaC":
        return K["flac"]
    if h[:4] == b"OggS":
        return K["ogg"]
    if h[:4] == b"FORM" and h[8:12] in (b"AIFF", b"AIFC"):
        return K["aiff"]
    if h[:4] == b"FORM" and h[8:12] in (b"DJVU", b"DJVM"):
        return K["djvu"]
    if h[:4] == b"MThd":
        return K["midi"]
    if h[:5] == b"#!AMR":
        return K["amr"]
    if h[:4] == b"caff":
        return K["caf"]
    if h[:4] == b"MAC ":
        return K["ape"]
    if h[:4] == b"wvpk":
        return K["wavpack"]
    if h[:16] == bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c"):
        return K["asf"]
    if h[:3] == b"FLV":
        return K["flv"]
    if len(h) >= 377 and h[0] == 0x47 and h[188] == 0x47 and h[376] == 0x47:
        return K["mpegts"]
    if len(h) >= 385 and h[4] == 0x47 and h[196] == 0x47:  # M2TS mit 4-Byte-Zeitstempel
        return K["mpegts"]
    if h[:4] in (b"\x00\x00\x01\xba", b"\x00\x00\x01\xb3"):
        return K["mpegps"]
    if len(h) >= 2 and h[0] == 0xFF and (h[1] & 0xF6) == 0xF0:
        return K["aac"]
    if len(h) >= 3 and h[0] == 0xFF and (h[1] & 0xE0) == 0xE0 and (h[1] & 0x06) != 0 and \
            (h[1] >> 3) & 3 != 1 and h[2] >> 4 != 0xF and (h[2] >> 2) & 3 != 3 and not _utf16_text(h):
        return K["mp3"]  # MPEG-Version, Bitrate und Abtastrate gültig (sonst z. B. Füllbytes 0xFF)
    if h[:6] == b"Rar!\x1a\x07":
        return K["rar"]
    if h[:6] == b"7z\xbc\xaf\x27\x1c":
        return K["7z"]
    if h[:2] == b"\x1f\x8b":
        return K["gzip"]
    if h[:3] == b"BZh" and h[3:4].isdigit():
        return K["bzip2"]
    if h[:6] == b"\xfd7zXZ\x00":
        return K["xz"]
    if h[:4] == b"\x28\xb5\x2f\xfd":
        return K["zstd"]
    if len(h) >= 8 and h[0] & 0xF0 == 0x50 and h[1:4] == b"\x2a\x4d\x18":  # „skippable frame“ vorweg (pzstd)
        n = 8 + int.from_bytes(h[4:8], "little")
        if n + 4 > len(h) or h[n:n + 4] == b"\x28\xb5\x2f\xfd":  # LZ4 nutzt dieselben Zusatzblöcke
            return K["zstd"]
    if h[:4] == b"MSCF":
        return K["cab"]
    if len(h) >= 262 and h[257:262] == b"ustar":
        return K["tar"]
    if len(h) >= 0x8006 and h[0x8001:0x8006] == b"CD001":
        return K["iso"]
    if h[:2] == b"MZ" and len(h) >= 0x40:
        off = struct.unpack("<I", h[0x3C:0x40])[0]
        if off + 4 <= len(h) and h[off:off + 4] == b"PE\x00\x00":
            return K["pe"]
        return K["pe"] if ext in K["pe"].extensions else None
    if h[:4] == b"\x7fELF":
        return K["elf"]
    if h[:4] in (b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe"):
        return K["macho"]
    if h[:4] == b"\xca\xfe\xba\xbe" and len(h) >= 8:
        # Java-Klasse (Version >= 45) oder Mach-O-Universal (wenige Architekturen)
        n = struct.unpack(">I", h[4:8])[0]
        return K["macho"] if n < 45 else K["java_class"]
    if h[:4] == b"\x00asm":
        return K["wasm"]
    if len(h) >= 4 and h[2:4] == b"\r\n" and h[0] != 0 and ext in ("pyc", "pyo"):
        return K["pyc"]
    if h[:8] == b"bplist00":
        return K["plist"]
    if h[:4] == b"book" and len(h) >= 48 and any(c < 9 for c in h[4:8]):
        return K["bookmark"]
    if h[:8] == b"\x00\x00\x00\x01Bud1":
        return K["ds_store"]
    if h[:4] in (b"\x00\x05\x16\x07", b"\x00\x05\x16\x00"):
        return K["appledouble"]
    if h[:16] == b"SQLite format 3\x00":
        return K["sqlite"]
    if h[:4] in (b"\x37\x7f\x06\x82", b"\x37\x7f\x06\x83") and h[4:8] == b"\x00\x2d\xe2\x18":  # Version 3007000
        return K["sqlite_wal"]
    if h[:8] == bytes.fromhex("d9d505f920a163d7") or (ext.endswith("-journal") and h[:8] == bytes(8)):
        return K["sqlite_journal"]
    if ext.endswith("-shm") and h[:4] in (b"\x18\xe2\x2d\x00", b"\x00\x2d\xe2\x18", bytes(4)) and len(h) >= 136:
        return K["sqlite_shm"]  # WAL-Index: Version 3007000 in der Byte-Reihenfolge des Rechners (oder leer)
    if h[:20] == bytes.fromhex("4c0000000114020000000000c000000000000046"):
        return K["lnk"]
    if h[:4] in (b"\x00\x01\x00\x00", b"true", b"ttcf"):
        return K["ttf"]
    if h[:4] == b"OTTO":
        return K["otf"]
    if h[:4] == b"wOFF":
        return K["woff"]
    if h[:4] == b"wOF2":
        return K["woff2"]
    if len(h) >= 78 and h[60:68] == b"BOOKMOBI":
        return K["mobi"]
    if len(h) >= 78 and h[60:68] == b"TEXtREAd":
        return K["pdb"]
    if h[:8] == b"\xeaDRMION\xee" or (h[:4] == b"CONT" and ext in ("kfx", "azw", "azw8", "azw9")) or \
            (h[:3] == b"TPZ" and ext in ("azw", "azw1", "tpz")):
        return K["kfx"]
    if h[:4] == b"ITSF":
        return K["chm"]
    if h[:4] == b"glTF":
        return K["glb"]
    if h[:7] == b"BLENDER":
        return K["blend"]
    if h[:18] == b"Kaydara FBX Binary":
        return K["fbx"]
    if h[:4] in (b"AC10",) and h[4:6].isdigit():
        return K["dwg"]
    if h[:4] in (b"\xfe\xed\xfe\xed", b"\xce\xce\xce\xce"):
        return K["jks"]
    if h[:22] == b"AutoCAD Binary DXF\r\n\x1a\x00":
        return K["dxf"]
    if h[:4] == b"ply\n" or h[:5] == b"ply\r\n":
        return K["ply"]
    if h[:1] == b"\x30" and size is not None:
        der = _der_kind(h, ext, size)
        if der is not None:
            return der
    if ext == "stl" and size is not None and size >= 84 and b"\x00" in h[:84 + 50]:
        end = 84 + 50 * struct.unpack("<I", h[80:84])[0]
        # genau passend oder mit Anhang (der Leser meldet „Daten nach dem Ende“)
        if end == size or (84 < end < size and b"facet" not in h[:600].lower()):
            return K["stl"]
    if h[8:12] == b"KBXf" and h[4:5] == b"\x01":  # GnuPG-Schlüsselbund (pubring.kbx), erster Block = Kopf
        return K["pgp"]
    if ext in ("gpg", "pgp", "sig", "key") and h and h[0] & 0x80 and \
            ((h[0] >> 2) & 0x0F if not h[0] & 0x40 else h[0] & 0x3F) in (1, 2, 3, 4, 5, 6, 8, 11):
        return K["pgp"]
    if h[:4] == b"%!PS":
        return K["postscript"]
    if h[:2] == b"BM" and len(h) >= 6 and size is not None:
        if struct.unpack("<I", h[2:6])[0] == size:
            return K["bmp"]
    if h[:4] == b"\x00\x00\x01\x00" and len(h) >= 6 and 0 < struct.unpack("<H", h[4:6])[0] < 256 \
            and ext in ("ico", "cur"):
        return K["ico"]
    if h.startswith((b"d8:announce", b"d13:announce-list", b"d10:created by", b"d4:info")) or \
            (re.match(rb"d\d{1,3}:[a-z]", h) and (ext == "torrent" or b"4:infod" in h)):
        return K["torrent"]
    if tail[-512:-508] == b"koly":
        return K["dmg"]
    return None


def _behind_id3(p: Path, head: bytes) -> FileKind | None:
    """FLAC oder AAC (ADTS) hinter ID3v2-Tags am Anfang (manche Programme setzen solche Tags vor jedes Format)."""
    pos = 0
    with p.open("rb") as f:
        for _ in range(8):
            f.seek(pos)
            h = f.read(10)
            if len(h) < 10 or h[:3] != b"ID3" or any(x & 0x80 for x in h[6:10]):
                break
            pos += 10 + ((h[6] << 21) | (h[7] << 14) | (h[8] << 7) | h[9]) + (10 if h[5] & 0x10 else 0)
        f.seek(pos)
        nxt = f.read(8)
    if nxt[:4] == b"fLaC":
        return K["flac"]
    if len(nxt) >= 2 and nxt[0] == 0xFF and (nxt[1] & 0xF6) == 0xF0:
        return K["aac"]
    return None


def detect(path: str | os.PathLike[str]) -> FileKind:
    """Dateityp einer Datei auf dem Datenträger."""
    p = Path(path)
    ext = p.suffix.lower().lstrip(".")
    size = p.stat().st_size
    if size == 0:
        return K["empty"]
    with p.open("rb") as f:
        head = f.read(max(HEAD_SIZE, 0x8010))
        tail = b""
        if size > 512:
            f.seek(size - 512)
            tail = f.read(512)
    kind = detect_bytes(head, ext=ext, size=size, tail=tail)
    if kind is not None and kind.kind == "zip":
        return _zip_kind(p, ext)
    if kind is not None and kind.kind == "mp3" and head[:3] == b"ID3":
        return _behind_id3(p, head) or kind
    if kind is not None and kind.kind != "unknown":
        return kind
    if p.name.startswith("._") and head[:4] == b"\x00\x05\x16\x07":
        return K["appledouble"]
    text = _text_kind(head[:HEAD_SIZE], ext, complete=size <= HEAD_SIZE)
    if text is not None:
        return text
    return kind or K["unknown"]
