"""Führt alle passenden Analysemodule aus und analysiert eingebettete Dateien rekursiv."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path

from ..core import progress
from ..core.detect import detect
from ..core.exiftool import ExifTool, ExifToolError, shared
from ..core.tools import ToolNotFoundError
from .base import Context, FileInput, Options
from .engines import ExifToolEngine, FfprobeEngine, MediaInfoEngine, SiegfriedEngine
from .model import EmbeddedItem, Report
from .special.ai import AiMarkers
from .special.apple import AppleIds
from .special.archive import Compressed, TarDetails, ZipDetails
from .special.archive2 import CabDetails, IsoDetails, RarDetails, SevenZipDetails
from .special.applefiles import Bookmark, DmgDetails, DsStore, IcnsDetails, IworkDetails, MobileProvision, PlistExtras
from .special.audio import ApeTag, BroadcastWav, Encoding, Id3Frames, ItunesPurchase
from .special.ebook import EpubDetails, MobiDetails
from .special.fonts import FontDetails
from .special.geodata import GeoDetails
from .special.icc import IccDisplay
from .special.images import Preview, PreviewCompare
from .special.jpeg import JpegSave
from .special.keys import KeyDetails
from .special.location import GpsDetails
from .special.mail import EmailDetails, MboxDetails
from .special.model3d import ModelDetails
from .special.outlook import MsgDetails
from .special.odf import OdfDetails
from .special.ole import OleDetails
from .special.ooxml import OoxmlDetails
from .special.pdf import PdfDetails
from .special.programs import (ArchivePrograms, ElfDetails, JavaClass, MachoDetails, PeDetails, PycDetails,
                               WasmDetails)
from .special.rtf import RtfDetails
from .special.shortcut import LnkDetails, UrlShortcut
from .special.sqlitedb import SqliteDetails, SqliteSidecar
from .special.sourcecode import Notebook, ProjectFile, SourceCode, TextDetails
from .special.svg import SvgTraces
from .special.torrent import TorrentDetails
from .special.timeinfo import TimeInfo
from .special.video import DjiSubtitles, MkvAttachments, Telemetry, VideoPreview
from .universal.ads_xattr import AdsXattr
from .universal.entropy import Entropy
from .universal.filename import Filename
from .universal.fsinfo import FsInfo
from .universal.hashes import Hashes
from .universal.signatures import Signatures
from .universal.strings import COST, Strings
from .universal.structure import Structure

# Reihenfolge wichtig: Spezial-Analysen nutzen die Ergebnisse der Engines (FileInput.exif/probe)
# Signatures nach ExifTool: kennt dann die Lage der Vorschaubilder (keine Fehlalarme „versteckte Datei“)
ANALYZERS = [FsInfo(), AdsXattr(), Filename(), Hashes(), Structure(), Strings(), Entropy(),
             SiegfriedEngine(), ExifToolEngine(), Signatures(), MediaInfoEngine(), FfprobeEngine(),
             Preview(), IccDisplay(), JpegSave(), GpsDetails(), TimeInfo(), AppleIds(), AiMarkers(), SvgTraces(), Telemetry(), DjiSubtitles(), VideoPreview(),
             MkvAttachments(), Id3Frames(), ApeTag(), Encoding(), ItunesPurchase(), BroadcastWav(),
             PdfDetails(), OoxmlDetails(), OleDetails(), OdfDetails(), RtfDetails(),
             DsStore(), Bookmark(), LnkDetails(), UrlShortcut(), EmailDetails(), MboxDetails(), MsgDetails(), FontDetails(), EpubDetails(), MobiDetails(), SqliteDetails(), SqliteSidecar(), GeoDetails(), TorrentDetails(), KeyDetails(), ModelDetails(), PlistExtras(), IworkDetails(), MobileProvision(), DmgDetails(), IcnsDetails(),
             PeDetails(), ElfDetails(), MachoDetails(), PycDetails(), JavaClass(), ArchivePrograms(), WasmDetails(),
             ZipDetails(), TarDetails(), Compressed(), SevenZipDetails(), RarDetails(), CabDetails(), IsoDetails(),
             TextDetails(), SourceCode(), Notebook(), ProjectFile()]
CHILD_ANALYZERS = [PreviewCompare()]

# Reihenfolge der Gruppen im Bericht (Präfixe); Rest dazwischen in Einfügereihenfolge
_GROUP_ORDER = ["Datei", "Dateityp", "Dateiname", "Alternative Datenströme", "Erweiterte Attribute", "AppleDouble",
                "Standort (GPS)", "Telemetrie (GPS-Verlauf)", "Geodaten", "Geodaten: Strecken", "Geodaten: Orte",
                "Geodaten: Messwerte", "Geodaten: weitere Angaben", "Aufnahmezeit", "KI-Kennzeichen",
                "C2PA (Content Credentials)", "iTunes-Kauf", "Vorschaubilder", "Zusatzteile (MPF/XMP)",
                "Bildschirmprofil (ICC)",
                "Apple-Kennungen", "SVG-Spuren", "ID3-Tag (alle Frames)", "ID3v1-Tag", "APE-Tag", "Broadcast-WAV",
                "MKV-Anhänge", "Telemetrie (Sensoren)", "JPEG-Speicherung", "Kodierung",
                "PDF-Fassungen", "PDF-Kommentare", "PDF-Formular", "PDF-Signaturen", "PDF-Anhänge",
                "PDF-Skripte und Aktionen", "PDF-Dokument", "PDF-Schriften",
                "Office-Fassungen", "Office-Speicherverlauf", "Office-Kommentare", "Office-Änderungen",
                "Office-Verknüpfungen", "Office-Dokument", "Eingebettetes Paket", "Makros", "OLE-Datei", "OLE-Streams",
                "Mögliche Geheimnisse", "Quellcode", "Projektdatei", "Jupyter-Notebook", "Textdatei",
                "Lesezeichen/Alias", "Verknüpfung (LNK)", "Internetverknüpfung (URL)", "Torrent", "Torrent: Dateien",
                "Torrent: weitere Angaben", "Schlüsseldatei", "Zertifikat", "Zertifikatsanfrage (CSR)",
                "Sperrliste (CRL)", "Signatur (PKCS#7/CMS)", "PKCS#12-Speicher", "Java-Schlüsselspeicher", "SSH-Schlüssel",
                "PGP-Schlüssel", "3D/CAD-Datei", "3D/CAD: Dateiverweise", "3D/CAD: Objekte und Materialien",
                "3D/CAD: weitere Angaben", "E-Mail", "E-Mail: Serverweg", "E-Mail: Aufbau",
                "E-Mail: weitere Kopfzeilen", "Outlook-Nachricht (MSG)", "Outlook-Nachricht: Empfänger", "Outlook-Nachricht: Termin/Kontakt",
                "Outlook-Nachricht: Anhänge", "Outlook-Nachricht: weitere Eigenschaften", "Mail-Postfach (mbox)", "Mail-Postfach: Nachrichten",
                "E-Book", "E-Book: Kauf und Kopierschutz", "E-Book: Calibre", "E-Book: Aufbau", "E-Book: weitere Metadaten",
                "Kindle-E-Book (MOBI)", "Kindle-E-Book: weitere EXTH-Einträge",
                "Schrift", "Schrift: Namenstabelle", "Schrift: WOFF-Metadaten", "Ordnerdaten (.DS_Store)", "Provisioning-Profil", "iWork-Dokument", "plist-Inhalt",
                "Disk-Image", "Windows-Programm", "Linux-Programm (ELF)", "macOS-Programm (Mach-O)", "Go-Bauinfos",
                "Java", "Python-Bytecode", "WebAssembly", "Code-Signatur", "ICNS-Symbol",
                "Komprimierte Datei", "ZIP-Archiv", "TAR-Archiv", "7z-Archiv", "RAR-Archiv", "CAB-Archiv", "ISO-Abbild",
                "ZIP-Inhalt", "TAR-Inhalt", "7z-Inhalt", "RAR-Inhalt", "CAB-Inhalt", "ISO-Inhalt",
                "ExifTool", "MediaInfo", "ffprobe", "Texte aus der Struktur", "Lesbare Texte", "Angehängte Daten",
                "Eingebettete Dateien", "Struktur", "Prüfsummen", "Entropie"]


def _group_rank(name: str) -> int:
    best = len(_GROUP_ORDER)
    for i, prefix in enumerate(_GROUP_ORDER):
        if name == prefix or name.startswith(prefix + ":") or name.startswith(prefix + " "):
            best = i
    return best


def _merge(report: Report, res) -> None:
    for g, fields in res.groups.items():
        report.groups.setdefault(g, []).extend(fields)
    for w in res.warnings:
        if w not in report.warnings:
            report.warnings.append(w)
    if res.preview and not report.preview:
        report.preview = res.preview


_TOOL_PREFIX = re.compile(r"\[[\w,.-]+ @ (?:0x)?[0-9a-fA-F]+\]\s*")  # ffmpeg: „[mov,mp4 @ 0000…] “


def _strip_path(text: str, path: Path) -> str:
    for p in sorted({str(path), str(path.absolute()), path.as_posix(), path.absolute().as_posix()}, key=len,
                    reverse=True):
        text = text.replace(p + ": ", "").replace(p, path.name)
    return text


def _scrub(res, path: Path) -> None:
    """Pfad der untersuchten (Temp-)Datei aus Hinweisen entfernen: sagt nichts und verrät den Benutzernamen."""
    for fields in res.groups.values():
        for fl in fields:
            if fl.name in ("Hinweis", "Fehler", "Warning", "Error") and isinstance(fl.value, str):
                fl.value = _strip_path(fl.value, path)
    res.warnings[:] = [_strip_path(w, path) for w in res.warnings]


def error_text(name: str, e: BaseException, path: Path) -> str:
    """Verständliche Meldung für ein gescheitertes Modul: Ursache auf Deutsch, technische Angabe kurz dahinter.

    Temp- und Dateipfade fallen weg (sie sagen nichts und verraten den Benutzernamen in Exporten)."""
    raw = _strip_path(str(e), path)
    lines = list(dict.fromkeys(x for x in (_TOOL_PREFIX.sub("", ln).strip() for ln in raw.splitlines()) if x))
    detail = "; ".join(lines)[:220] or type(e).__name__
    if getattr(e, "winerror", None) == 4551 or "Application Control policy" in detail:
        return (f"{name}: Windows (Smart App Control) blockiert ein benötigtes Programm oder eine Bibliothek; "
                f"die Datei selbst ist in Ordnung")
    if isinstance(e, (ExifToolError, RuntimeError)) and type(e) is not NotImplementedError:
        if "Zeitüberschreitung" in detail:
            return f"{name}: keine Antwort in der vorgesehenen Zeit (abgebrochen)"
        return f"{name}: konnte die Datei nicht lesen – beschädigt, abgeschnitten oder ungewöhnlich ({detail})"
    return (f"{name}: Auswertung abgebrochen – Datei vermutlich beschädigt, abgeschnitten oder ungewöhnlich "
            f"aufgebaut ({type(e).__name__}: {detail})")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def inspect_path(path: str | os.PathLike[str], options: Options | None = None,
                 exiftool: ExifTool | None = None) -> Report:
    """Analysiert eine Datei vollständig (inkl. eingebetteter Dateien). Ändert nichts an der Datei."""
    p = Path(path).absolute()
    if not p.is_file():
        raise FileNotFoundError(f"Keine Datei: {p}")
    options = options or Options()
    errors: list[str] = []
    et = exiftool
    if et is None and options.engines:
        try:
            et = shared()
            et.start()
        except (ToolNotFoundError, OSError) as e:
            errors.append(f"ExifTool: {e}")
            et = None
    with tempfile.TemporaryDirectory(prefix="remmeta-") as tmp:
        ctx = Context(options, Path(tmp), et)
        report = _inspect(p, p.name, 0, ctx, origin="", offset=None, ancestors=set())
    report.errors[:0] = errors
    report.path = str(p)
    return report


def _inspect(path: Path, display: str, depth: int, ctx: Context, *, origin: str, offset: int | None,
             ancestors: set[str]) -> Report:
    kind = detect(path)
    f = FileInput(path, kind, display_name=display, depth=depth, origin=origin)
    report = Report(name=display, size=f.size, kind=kind.kind, family=kind.family, label=kind.label, mime=kind.mime,
                    origin=origin, offset=offset, depth=depth)
    lim = ctx.options.limits
    children: list[EmbeddedItem] = []
    if f.is_top:  # was bei großen Dateien dauert: Prüfsummen, Signatursuche, Textsuche
        progress.expect(f.size + min(f.size, lim.max_scan_bytes) + COST * min(f.size, lim.max_strings_bytes))
    try:
        for a in ANALYZERS:
            try:
                if not a.can_analyze(f, ctx):
                    continue
                res = a.analyze(f, ctx)
            except Exception as e:  # ein Modul darf nicht alles zum Absturz bringen
                report.errors.append(error_text(a.name, e, path))
                continue
            _scrub(res, path)
            _merge(report, res)
            if isinstance(a, Signatures):
                children[:0] = res.children  # wie früher zuerst: bei Duplikaten zählen Name und Herkunft dieser Funde
            else:
                children += res.children
        # Bereiche aus dieser Datei (Signatursuche, angehängte Daten) in den Temp-Ordner kopieren
        recurse = ctx.options.recurse and depth < lim.max_depth
        for item in children:
            if item.path is not None or item.offset is None or not recurse:
                continue
            if item.size > lim.max_child_size or ctx.extracted_total + item.size > lim.max_total_extracted:
                continue
            dst = ctx.new_temp_path(item.name)
            with open(dst, "wb") as out:
                for pos in range(item.offset, item.offset + item.size, 1 << 22):
                    out.write(f.data[pos:min(pos + (1 << 22), item.offset + item.size)])
            ctx.extracted_total += item.size
            item.path = dst
        for a in CHILD_ANALYZERS:
            try:
                _merge(report, a.analyze_children(f, ctx, children))
            except Exception as e:
                report.errors.append(error_text(a.name, e, path))
    finally:
        f.close()

    report.groups = dict(sorted(report.groups.items(), key=lambda kv: _group_rank(kv[0])))
    if not children:
        return report
    if not (ctx.options.recurse and depth < lim.max_depth):
        report.skipped_children = [f"{c.name} (Tiefenlimit)" for c in children]
        return report

    own = ancestors | {_sha256(path)}
    seen: dict[str, str] = {}
    dups: dict[str, tuple[str, list[str]]] = {}  # Prüfsumme → (ursprüngliche Herkunft, weitere Fundstellen)
    for item in children:
        if item.path is None:
            report.skipped_children.append(f"{item.name} ({item.size} B, Größenlimit)")
            continue
        if len(report.children) >= lim.max_children:
            report.skipped_children.append(f"{item.name} (Anzahl-Limit)")
            continue
        digest = _sha256(item.path)
        if digest in own:
            continue  # gleiche Daten wie eine übergeordnete Datei
        if digest in seen:
            dup = next(c for c in report.children if c.name == seen[digest])
            base, more = dups.setdefault(digest, (dup.origin, []))
            more.append(item.origin if item.name == dup.name else f"{item.name} ({item.origin})")
            extra = f" und {len(more) - 5} weitere mit gleichem Inhalt" if len(more) > 5 else ""
            dup.origin = f"{base}; auch: {', '.join(more[:5])}{extra}"  # bei vielen gleichen Einträgen kurz halten
            continue
        seen[digest] = item.name
        origin = item.origin + (f" – {item.note}" if item.note else "")
        child = _inspect(item.path, item.name, depth + 1, ctx, origin=origin, offset=item.offset, ancestors=own)
        report.children.append(child)
    return report
