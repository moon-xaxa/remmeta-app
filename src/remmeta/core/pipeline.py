"""Ablauf beim Bereinigen: Typ erkennen → Handler wählen → im Temp-Ordner bereinigen → Ausgabe frisch schreiben →
Ergebnis neu einlesen (PLAN.md Grundsätze 1–6). Das Original wird nur gelesen.

Nach dem Schreiben wird die Kopie neu gelesen und gegen eine enge Liste harmloser Angaben geprüft (``residual``);
alles andere wird als Hinweis gemeldet.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path

from ..handlers import CleanError, Options, Unsupported, handler_for
from ..i18n import tr
from ..inspect.special.sourcecode import LANGUAGES
from . import fsclean, residual
from .detect import detect
from .exiftool import ExifTool, ExifToolError, shared
from .report import CLEAN, ERROR, HINTS, SKIPPED, UNSUPPORTED, CleanReport, metadata_entries


@dataclass(frozen=True)
class CleanOptions:
    out_dir: Path | None = None  # None: neben dem Original
    rename: bool = False  # Dateinamen neutralisieren (datei_0001.jpg)
    fixed_time: bool = False  # Zeitstempel auf 2000-01-01 statt Bereinigungszeitpunkt
    handler: Options = field(default_factory=Options)


def collect(paths: Iterable[str | Path]) -> list[tuple[Path, Path]]:
    """(Datei, Unterordner fürs Spiegeln im Zielordner). Ordner werden rekursiv gelesen."""
    out: list[tuple[Path, Path]] = []
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            for f in sorted(x for x in p.rglob("*") if x.is_file() and not x.name.endswith(".remmeta-tmp")):
                out.append((f, Path(p.resolve().name) / f.relative_to(p).parent))
        else:
            out.append((p, Path()))
    return out


# Endungen, die beim neutralen Umbenennen einer Textdatei bleiben (andere könnten sprechend sein: „Notizen.Muster“)
_TEXT_SUFFIXES = {f".{x}" for x in (*LANGUAGES, "txt", "csv", "tsv", "log", "srt", "vtt", "ass", "rst", "bib", "diff",
                                    "patch", "jsonl", "geojson", "vcf", "ics", "lrc", "m3u", "m3u8")}


def _is_text(kind) -> bool:
    return kind.kind in ("text", "json")


def _read(et: ExifTool, path: Path, kind) -> dict:
    """ExifTool-Ausgabe; bei Textdateien leer: sie haben keine Metadaten (ExifTool zählt nur Zeilen und macht aus dem
    Inhalt von JSON Felder, bei großen Dateien dauert das Minuten)."""
    return {} if _is_text(kind) else et.read(path)


def _read_errors(meta: dict) -> list[str]:
    return [str(v) for k, v in meta.items() if k.partition(" (")[0] == "ExifTool:Error"]


def clean_file(src: Path, opts: CleanOptions = CleanOptions(), *, rel_dir: Path = Path(), index: int = 1,
               et: ExifTool | None = None, written: Collection[Path] = ()) -> CleanReport:
    """Eine Datei bereinigen. ``written``: Kopien, die dieser Durchlauf schon geschrieben hat."""
    rep = CleanReport(str(src))
    if not src.is_file():
        rep.error = "Datei nicht gefunden"
        return rep
    try:
        kind = detect(src)
    except OSError as e:
        rep.error = f"Datei nicht lesbar: {e}"
        return rep
    rep.kind, rep.kind_label = kind.kind, kind.label
    handler = handler_for(kind)
    if handler is None:
        rep.status = UNSUPPORTED
        rep.error = f"{kind.label} wird noch nicht unterstützt (kommt später)"
        if kind.kind == "ole" and src.suffix.lower()[:4] in (".doc", ".xls", ".ppt") and src.suffix.lower()[4:]:
            rep.error = "Passwortgeschützte Datei: bitte zuerst ohne Passwort speichern"  # verschlüsselte DOCX/XLSX/PPTX
        return rep
    if _is_clean_copy(src, opts, handler, kind):
        rep.status = SKIPPED
        return rep
    et = et or shared()
    first: dict = {}
    try:
        first = _read(et, src, kind)
        rep.before = metadata_entries(first)
    except ExifToolError as e:
        rep.warnings.append(f"Metadaten des Originals nicht lesbar: {e}")

    ext = "." + (kind.extensions[0] if kind.extensions else "txt" if _is_text(kind) else "bin")
    with tempfile.TemporaryDirectory(prefix="remmeta-") as td:
        tmp = Path(td) / f"bereinigt{ext}"
        try:
            res = handler.clean(src, tmp, opts.handler, kind=kind)
            # neutraler Name: auch die Endung nur, wenn sie zum Typ passt („Foto.Erika Muster“ hat sonst eine sprechende)
            suffix = src.suffix.lower()
            if suffix.lstrip(".") not in kind.extensions and not (_is_text(kind) and suffix in _TEXT_SUFFIXES):
                suffix = ext
            name = f"{tr('datei')}_{index:04d}{suffix}" if opts.rename else None
            want = fsclean.output_path(src, out_dir=opts.out_dir, rel_dir=rel_dir, new_name=name)
            # früherer Durchlauf mit genau diesem Ergebnis: nichts schreiben (sonst entstünde „x_clean (2)“)
            old = fsclean.existing_copy(tmp, want, source=src, neutral=opts.rename, fixed_time=opts.fixed_time,
                                        ignore=written)
            final = old or fsclean.finalize(tmp, want, source=src, fixed_time=opts.fixed_time)
        except Unsupported as e:
            rep.status = UNSUPPORTED
            rep.error = str(e)
            return rep
        except CleanError as e:
            rep.error = str(e)
            return rep
        except OSError as e:
            rep.error = f"Schreiben fehlgeschlagen: {e}"
            return rep
    rep.output = str(final)
    rep.removed = res.removed
    rep.warnings += res.warnings
    if streams := fsclean.alternate_streams(final):
        rep.warnings.append("Die Kopie hat zusätzliche Datenströme (ADS): " + ", ".join(streams))
    try:
        meta = _read(et, final, kind)
    except ExifToolError as e:
        rep.status = ERROR
        rep.error = f"Kopie ließ sich nicht nachprüfen: {e}"
        return rep
    rep.after = metadata_entries(meta)
    # Auch melden, wenn ExifTool schon das Original nicht lesen konnte: ungeprüft ist nie „sauber“. Ausnahme MP3/AAC:
    # nackte Frames erkennt es oft nicht (MPEG-2-AAC, Layer II), dort prüft remmeta selbst Frame für Frame
    if kind.kind not in ("mp3", "aac") and (broken := _read_errors(meta)):
        rep.warnings.append("ExifTool konnte die Kopie nicht vollständig lesen; die Nachkontrolle ist deshalb "
                            "unvollständig: " + "; ".join(broken))
    left = residual.unexpected(meta)
    for key in _bare_previews(et, final, residual.embedded(left)):
        del left[key]  # nacktes JPEG ohne Metadaten: geprüft, harmlos
    if left:
        rep.residual = list(left)
        if emb := residual.embedded(left):
            rep.warnings.append("Die Kopie enthält noch eingebettete Dateien, deren Inhalt nicht geprüft wurde (können "
                                "Ort, Gerät oder Namen enthalten): " + ", ".join(emb))
        rep.warnings.append("Nach dem Bereinigen noch vorhanden (bitte prüfen): "
                            + "; ".join(f"{k} = {v[:60]}" for k, v in left.items()))
    rep.status = SKIPPED if old else HINTS if rep.warnings else CLEAN
    return rep


def _is_clean_copy(src: Path, opts: CleanOptions, handler, kind) -> bool:
    """Eigene Kopie aus einem früheren Durchlauf, an der sich nichts geändert hat: Bereinigen ändert kein Byte mehr.

    Geprüft wird ohne Paranoid-Modus (Neukodieren ändert immer etwas); der gilt dann fürs Original daneben."""
    if not fsclean.is_own_copy(src, out_dir=opts.out_dir, only_with_original=opts.handler.paranoid):
        return False
    with tempfile.TemporaryDirectory(prefix="remmeta-") as td:
        tmp = Path(td) / f"pruefung.{kind.extensions[0] if kind.extensions else 'bin'}"
        try:
            handler.clean(src, tmp, replace(opts.handler, paranoid=False), kind=kind)
            return fsclean.is_current(src, tmp)
        except (CleanError, OSError):  # auch Unsupported: normal weiter, dort wird es gemeldet
            return False


def folder_names(rels: Iterable[str | Path]) -> list[str]:
    """Ordnernamen, die beim Spiegeln im Zielordner erhalten bleiben (auch bei ``--rename``)."""
    return list(dict.fromkeys(part for rel in rels for part in Path(rel).parts if part not in ("", ".")))


# Vorschaubilder, die die Nachkontrolle selbst öffnen kann (JPEG); Video, Tiefenkarten usw. bleiben ungeprüft
_PREVIEW_TAGS = {"ThumbnailImage", "PreviewImage", "OtherImage"}


def _bare_previews(et: ExifTool, path: Path, keys: list[str]) -> list[str]:
    """Die eingebetteten Vorschaubilder unter ``keys``, die nur Bilddaten enthalten (TB1d: Sony-HEIF behält ein
    JPEG-Vorschaubild ohne jedes APP-Segment). Alle Vorkommen eines Tags müssen nackt sein, sonst bleibt die Warnung."""
    from ..handlers import jpegseg

    out: list[str] = []
    for key in keys:
        tag = key.partition(":")[2].split(" (")[0]
        if tag not in _PREVIEW_TAGS:
            continue
        with tempfile.TemporaryDirectory(prefix="remmeta-vorschau-") as td:
            try:
                et.execute("-a", "-b", f"-{tag}", "-W", str(Path(td) / "v%-c.bin"), str(path.absolute()),
                           timeout=60)
            except ExifToolError:
                continue
            files = list(Path(td).iterdir())
            if files and all(jpegseg.is_bare(f.read_bytes()) for f in files):
                out += [k for k in keys if k.partition(":")[2].split(" (")[0] == tag and k not in out]
    return out


def clean_paths(paths: Iterable[str | Path], opts: CleanOptions = CleanOptions(), *,
                progress: Callable[[CleanReport], None] | None = None) -> list[CleanReport]:
    reports: list[CleanReport] = []
    written: set[Path] = set()
    for i, (src, rel) in enumerate(collect(paths), 1):
        try:
            rep = clean_file(src, opts, rel_dir=rel, index=i, written=written)
        except Exception as e:  # unerwartet: Fehler dieser Datei, die übrigen laufen weiter (wie in der App)
            rep = CleanReport(str(src), error=f"{type(e).__name__}: {e}")
        if rep.output and rep.status != SKIPPED:
            written.add(Path(rep.output))
        reports.append(rep)
        if progress:
            progress(rep)
    return reports


def exit_code(reports: list[CleanReport]) -> int:
    """0 nur, wenn alles bereinigt wurde (PLAN.md Abschnitt 7: Fehler oder „nicht unterstützt“ → ≠ 0)."""
    return 0 if reports and all(r.status in (CLEAN, HINTS, SKIPPED) for r in reports) else (
        2 if any(r.status == ERROR for r in reports) else 1)


__all__ = ["CleanOptions", "clean_file", "clean_paths", "collect", "exit_code", "folder_names",
           "SKIPPED", "UNSUPPORTED"]
