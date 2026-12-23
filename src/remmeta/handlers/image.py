"""Bilder bereinigen (PLAN.md Abschnitt 5.1): JPEG, PNG, WebP, GIF (M1a/M1b), HEIC/HEIF und AVIF (M1b).
Paranoid-Modus (M1c, ``reencode``): danach zusätzlich aus den Pixeln neu kodieren; HEIC geht nicht (Hinweis).

Zwei Stufen: ExifTool entfernt alle Metadaten und übernimmt nur Orientation und ICC-Profil
(``-all= -tagsFromFile @ -Orientation -ICC_Profile``). Danach wird die Datei aus erlaubten Teilen neu
zusammengesetzt (``jpegseg``/``pngchunks``/``webpchunks``/``gifblocks``), was auch alles nach dem Bildende
abschneidet; ein gerätespezifisches Farbprofil wird auf die Farbdaten reduziert (``icc``). Zum Schluss müssen die
dekodierten Pixel (bei Animationen: aller Einzelbilder) exakt denen des Originals entsprechen.

HEIF (HEIC, AVIF) baut nur ExifTool um (Offsets in ``iloc``); ``heif`` prüft danach, dass keine EXIF-/XMP-Einträge
übrig sind und die kodierten Bilddaten Byte für Byte gleich sind (statt Pixelvergleich: HEIC lässt sich ohne
GPL-Baustein nicht dekodieren). Ein gerätespezifisches Farbprofil schreibt ExifTool entschärft zurück (TB1b);
Bildfolgen (``moov``) verlieren Zeiten, Handler-Namen und ``udta``/``meta`` ohne Verschieben (``heif.scrub_moov``).

Handy-JPEGs mit MPF (Gain-Map für HDR, Tiefenkarte) enthalten nach dem Hauptbild weitere Bilder; Pillow liest sie
als Einzelbilder einer „MPO“-Datei. Verglichen wird nur das Hauptbild, die Zusatzbilder fallen weg (TB1b).

Warnungen von ExifTool beim Schreiben betreffen das Original („ICC_Profile deleted“, obwohl es gleich wieder
übernommen wird; „[minor] Text chunk after IDAT“ …) und kommen deshalb nicht in den Bericht. Maßgeblich sind die
eigenen Prüfungen danach.
"""

from __future__ import annotations

import hashlib
import os
from collections import Counter
from pathlib import Path

from ..core.detect import K, FileKind
from ..core.exiftool import ExifTool, ExifToolError, WriteResult, shared
from . import gifblocks, heif, icc, jpegseg, pngchunks, reencode, webpchunks
from .base import CleanError, Unsupported, HandlerResult, Options


def _keep_icc(data: bytes) -> tuple[bytes, bool]:
    return data, False


# Dateityp → (Strukturmodul, dessen Fehlerklasse, ICC entschärfen, Prüfung der Ausgabe)
_STRUCT = {
    "jpeg": (jpegseg, jpegseg.JpegError, icc.jpeg_sanitize, "pixels"),
    "png": (pngchunks, pngchunks.PngError, icc.png_sanitize, "pixels"),
    "webp": (webpchunks, webpchunks.WebpError, icc.webp_sanitize, "pixels"),
    "gif": (gifblocks, gifblocks.GifError, icc.gif_sanitize, "pixels"),
    "heic": (heif, heif.HeifError, _keep_icc, "heif"),
    "avif": (heif, heif.HeifError, _keep_icc, "heif"),
}
MAX_FRAMES = 2000
# Endungen, unter denen ExifTool den jeweiligen Typ schreibt
_WRITABLE = {"jpeg": {".jpg", ".jpeg"}, "png": {".png"}, "webp": {".webp"}, "gif": {".gif"},
             "heic": {".heic", ".heif", ".hif"}, "avif": {".avif"}}
_RAW_HINT = ("Diese Spielart des Dateityps (Inhalt passt nicht zum Dateikopf, z. B. RAW mit JPEG-Kopf) wird noch "
             "nicht unterstützt")


def _pixels(path: Path) -> tuple[str, tuple[int, int], int, str]:
    """(Modus, Größe, Anzahl Einzelbilder, Prüfsumme über alle Einzelbilder). Bei JPEG mit MPF nur das Hauptbild."""
    from PIL import Image, ImageSequence

    h = hashlib.sha256()
    n = 0
    with Image.open(path) as im:
        mode, size = im.mode, im.size
        for frame in ([im] if im.format == "MPO" else ImageSequence.Iterator(im)):
            frame.load()
            h.update(frame.tobytes())
            n += 1
            if n >= MAX_FRAMES:
                break
    return mode, size, n, h.hexdigest()


def _strip_path(msg: str, path: Path) -> str:
    """ExifTool hängt den (temporären) Dateinamen an: „… - C:/…/datei.jpg“ → nur die Meldung."""
    for p in (os.fspath(path.absolute()), path.absolute().as_posix()):
        msg = msg.replace(f" - {p}", "")
    return msg


def _unsupported_hint(errors: list[str], kind: str, data: bytes) -> str:
    """ExifTool kann manche Spielarten nicht schreiben („Can't create … files from scratch/other types“): Bildfolgen
    ohne Einzelbild (HEIF/AVIF ohne ``meta``), Einzelbilder aus MJPEG-Videos (``AVI1``, ohne Huffman-Tabellen), RAW
    mit JPEG-Kopf."""
    text = " ".join(errors)
    if "from scratch" not in text and "from other types" not in text:
        return ""
    if kind in ("heic", "avif"):
        return "Reine Bildfolge ohne Einzelbild (z. B. animiertes AVIF) wird noch nicht unterstützt"
    if kind == "jpeg" and data[6:10] == b"AVI1":
        return "Einzelbild aus einem Bewegt-JPEG-Video (MJPEG) wird noch nicht unterstützt"
    return _RAW_HINT


class ImageHandler:
    name = "Bild"
    kinds = frozenset(_STRUCT)

    def __init__(self, et: ExifTool | None = None) -> None:
        self._et = et

    def can_handle(self, kind: FileKind) -> bool:
        return kind.kind in self.kinds

    def clean(self, src: Path, dst: Path, opts: Options, *, kind: FileKind) -> HandlerResult:
        mod, err, icc_sanitize, check = _STRUCT[kind.kind]
        if src.suffix.lower().lstrip(".") in K["raw"].extensions + K["cr3"].extensions:
            raise Unsupported(_RAW_HINT)  # hinter dem JPEG-Kopf liegen die RAW-Daten; sie gingen sonst verloren
        res = HandlerResult()
        original = src.read_bytes()
        stage = dst.with_name(dst.stem + ".exiftool" + dst.suffix)
        # Angehängte Daten vorher abschneiden (ExifTool bricht bei WebP/HEIF sonst ab); in einer Temp-Kopie
        feed = src
        broken = ""
        try:
            prepared = getattr(mod, "feed", lambda d: d[:mod.end(d)])(original)
        except err as e:
            prepared, broken = original, str(e)  # Struktur unklar: ExifTool entscheiden lassen, geprüft wird danach
        # AVIF-Bildfolge mit Hauptmarke „avis“: ExifTool schreibt sie nicht („Can't create MOV files from scratch“),
        # mit „avif“ schon; die Marke wird danach zurückgesetzt (ftyp steht vorn, ExifTool verschiebt es nicht)
        brand = prepared[8:12] if prepared[4:8] == b"ftyp" and prepared[8:12] == b"avis" else b""
        if brand:
            prepared = prepared[:8] + b"avif" + prepared[12:]
        # ExifTool schreibt nur, wenn die Endung zum Inhalt passt („bild.jfif“, ein WebP namens „bild.jpg“, ohne
        # Endung …) → sonst eine Temp-Kopie mit der richtigen Endung
        if prepared != original or src.suffix.lower() not in _WRITABLE[kind.kind]:
            feed = dst.with_name(dst.stem + ".eingang" + dst.suffix)
            feed.write_bytes(prepared)
        et = self._et or shared()
        try:
            out = WriteResult.parse(et.execute(
                "-all=", "-tagsFromFile", "@", "-Orientation", "-ICC_Profile",
                "-o", os.fspath(stage.absolute()), os.fspath(feed.absolute()), timeout=300))
        except ExifToolError as e:
            raise CleanError(f"ExifTool: {e}") from e
        finally:
            if feed != src:
                feed.unlink(missing_ok=True)
        if out.errors or not stage.is_file():
            stage.unlink(missing_ok=True)
            if hint := _unsupported_hint(out.errors, kind.kind, original):
                raise Unsupported(hint)
            if broken:  # eigene Diagnose ist verständlicher als ExifTools englische Meldung
                raise CleanError(f"Datei beschädigt: {broken}")
            raise CleanError("ExifTool konnte die Datei nicht bereinigen: "
                             + ("; ".join(_strip_path(e, feed) for e in out.errors) or "keine Ausgabe"))
        if brand:
            staged = bytearray(stage.read_bytes())
            if staged[4:12] != b"ftypavif":
                stage.unlink(missing_ok=True)
                raise CleanError("ExifTool hat den Dateikopf (ftyp) verändert – abgebrochen.")
            staged[8:12] = brand
            stage.write_bytes(staged)
        heif_notes, heif_icc = self._heif_extras(stage, et) if check == "heif" else ([], False)
        try:
            cleaned, extra = mod.rebuild(stage.read_bytes())
            if kind.kind == "png":
                cleaned = pngchunks.restore_color(prepared, cleaned)  # ExifTool löscht gAMA/sRGB mit
            cleaned, icc_changed = icc_sanitize(cleaned)
        except err as e:
            raise CleanError(f"Datei beschädigt: {e}") from e
        except icc.IccError as e:
            raise CleanError(f"Farbprofil beschädigt: {e}") from e
        finally:
            stage.unlink(missing_ok=True)
        dst.write_bytes(cleaned)

        res.removed = list((Counter(mod.describe(original)) - Counter(mod.describe(cleaned))).elements())
        res.removed += [x for x in extra if x not in res.removed] + heif_notes
        if icc_changed or heif_icc:
            res.removed.append("Gerätedaten im Farbprofil (z. B. Seriennummer des Bildschirms, Kalibrierung, Datum)")
        if check == "heif":
            try:
                same = heif.same_image(original, cleaned)
            except heif.HeifError as e:
                raise CleanError(f"Bereinigte Kopie ließ sich nicht prüfen ({e}) – abgebrochen.") from e
            if not same:
                raise CleanError("Die Bilddaten der Kopie weichen vom Original ab – abgebrochen.")
        else:
            self._verify(src, dst, res)
            if kind.kind == "png" and pngchunks.broken_pixels(cleaned):
                res.warnings.append("Die Bilddaten sind beschädigt; ob dahinter noch etwas steht, ließ sich nicht prüfen.")
        if opts.paranoid:
            self._paranoid(dst, kind.kind, mod, err, res)
        return res

    @staticmethod
    def _heif_extras(stage: Path, et: ExifTool) -> tuple[list[str], bool]:
        """Nach ExifTool: Bildfolge (``moov``) säubern, gerätespezifisches Farbprofil entschärft zurückschreiben."""
        data = stage.read_bytes()
        try:
            data, _labels = heif.blank_metadata(data)  # was ExifTool stehen lässt (idat); Bericht: describe
            data, notes = heif.drop_foreign(data)  # z. B. Motion-Photo-Video (mpvd) mit GPS
            data, moov_notes = heif.scrub_moov(data)
            data, name_notes = heif.blank_names(data)
            data, text_notes = heif.blank_texts(data)
            data, tail_notes = heif.zero_jpeg_tails(data)
            notes += moov_notes + name_notes + text_notes + tail_notes
            # alle Profile an Ort und Stelle entschärfen (iPhone-HEIC hat zwei, ExifTool schreibt nur eines)
            data, icc_changed, icc_fits = heif.replace_icc(data, icc.sanitize)
            profiles = heif.icc_profiles(data)
        except heif.HeifError as e:
            raise CleanError(f"Datei beschädigt: {e}") from e
        except icc.IccError as e:
            raise CleanError(f"Farbprofil beschädigt: {e}") from e
        stage.write_bytes(data)
        if icc_fits:
            return notes, icc_changed
        new = None  # Rückfall: ein entschärftes Profil ist größer als das alte → über ExifTool (nur das erste)
        for profile in profiles:
            cand, changed = icc.sanitize(profile)
            if changed:
                new = cand
        if new is None:
            return notes, icc_changed
        prof = stage.with_name(stage.stem + ".icc")
        prof.write_bytes(new)
        try:
            out = WriteResult.parse(et.execute("-overwrite_original", f"-ICC_Profile<={os.fspath(prof.absolute())}",
                                               os.fspath(stage.absolute()), timeout=300))
        except ExifToolError as e:
            raise CleanError(f"ExifTool: {e}") from e
        finally:
            prof.unlink(missing_ok=True)
        if out.errors:
            raise CleanError("Farbprofil ließ sich nicht entschärfen: "
                             + "; ".join(_strip_path(e, stage) for e in out.errors))
        return notes, True

    @staticmethod
    def _paranoid(dst: Path, kind: str, mod, err, res: HandlerResult) -> None:
        """Normal bereinigte Kopie zusätzlich aus den Pixeln neu kodieren (verlustbehaftet bei JPEG/AVIF/WebP)."""
        if kind not in reencode.SUPPORTED:
            res.warnings.append(f"Paranoid-Modus bei {kind.upper()} nicht möglich (Neu-Kodieren ginge nur mit einem "
                                "GPL-Baustein); die Kopie ist normal bereinigt.")
            return
        out = reencode.reencode(dst.read_bytes(), kind)
        try:
            data, _ = mod.rebuild(out.data)  # was Pillow schreibt, geht noch einmal durch dieselbe Prüfung
            if kind == "png":
                data, _ = icc.png_sanitize(data)  # Farbprofil gleich gepackt wie beim normalen Bereinigen
        except err as e:
            raise CleanError(f"Paranoid-Modus: neu kodierte Datei ungültig ({e})") from e
        dst.write_bytes(data)
        res.removed.append(f"Bild neu kodiert (Paranoid-Modus): {out.note}")

    @staticmethod
    def _verify(src: Path, dst: Path, res: HandlerResult) -> None:
        """Ausgabe muss sich öffnen lassen und dieselben Pixel liefern (sauber, aber kaputt ist auch ein Fehler)."""
        from PIL import Image

        try:
            before = _pixels(src)
        except Image.DecompressionBombError:
            res.warnings.append("Bild sehr groß: Pixelvergleich übersprungen.")
            return
        except Exception:
            before = None
        try:
            after = _pixels(dst)
        except Exception as e:
            if before is None:
                res.warnings.append("Das Original lässt sich nicht vollständig dekodieren; die Kopie ebenso.")
                return
            raise CleanError(f"Bereinigte Kopie ist kein gültiges Bild ({e}) – abgebrochen.") from e
        if before is None:
            res.warnings.append("Das Original lässt sich nicht vollständig dekodieren; Pixelvergleich nicht möglich.")
        elif before != after:
            raise CleanError("Die Pixel der Kopie weichen vom Original ab – abgebrochen.")
