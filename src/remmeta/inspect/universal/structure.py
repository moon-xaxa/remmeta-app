"""Struktur-Ansicht (Blöcke mit Offsets), Texte aus der Struktur und ZIP-Einträge als eingebettete Dateien."""

from __future__ import annotations

import re
import zipfile

from .. import formats
from ..base import Context, FileInput, ZIP_ERRORS
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult, EmbeddedItem
from ..sensitive import CAT_DEVICE, CAT_PERSON, CAT_PLACE, CAT_SOFTWARE, CAT_TEXT, CAT_TIME, classify
from .fsinfo import human_size

GROUP = "Struktur"
GROUP_TEXTS = "Texte aus der Struktur"
MAX_FIELDS = 1500
# Office/OpenDocument: XML-Teile lesen die Spezial-Analysen; als eingebettete Dateien nur Bilder, Objekte usw.
_DOC_FAMILIES = ("office", "odf")
_DOC_XML = (".xml", ".rels")
# Einträge, die die Spezial-Analyse der Containerdatei schon zusammenfasst (iWork-Datenblöcke, Java-Klassen)
_SUMMARIZED = {"iwork": (".iwa",), "jar": (".class",), "apk": (".class",)}

# Bezeichnungen der Texte aus formats.py (deutsch oder QuickTime-Atom „©xyz“) → (Risiko, Kategorie)
_TEXT_KINDS: list[tuple[tuple[str, ...], str, str]] = [
    (("Erstellt", "Geändert", "Zeitzone", "Erstellzeit", "Original-Zeit", "Erstelldatum", "Aufnahmedatum",
      "SMPTE-Zeit", "©day"), RISK_INFO, CAT_TIME),
    (("Software", "MuxingApp", "WritingApp", "Programmname", "Gerätedaten von", "©swr", "©too", "©enc"),
     RISK_INFO, CAT_SOFTWARE),
    (("Gerätename", "©mak", "©mod"), RISK_INFO, CAT_DEVICE),
    (("DocType", "CodecID", "Sprache", "Anhang-MIME", "Tag-Name", "Genre", "Titelnummer"), "", ""),
    (("©xyz", "Archivort"), RISK_WARN, CAT_PLACE),
    (("Künstler", "Copyright", "Techniker", "Bearbeiter", "Auftraggeber", "©ART", "©aut", "©wrt", "©cpy"),
     RISK_WARN, CAT_PERSON),
]


# ISO 6709 (QuickTime ©xyz, com.apple.quicktime.location.ISO6709): Breite und Länge mit Vorzeichen, optional Höhe, „/“
_ISO6709 = re.compile(r"^[+-]\d{2}(?:\.\d+)?[+-]\d{3}(?:\.\d+)?(?:[+-]\d+(?:\.\d+)?)?(?:CRS[^/]*)?/$")


def text_kind(label: str, value: str = "") -> tuple[str, str]:
    """Risiko und Kategorie eines Strukturtexts nach seiner Bezeichnung; Unbekanntes gilt als freier Text.
    Ein Ort nach ISO 6709 („+47.49+019.49/“) gilt unabhängig von der Bezeichnung als Ort."""
    if _ISO6709.match(value.strip()):
        return RISK_WARN, CAT_PLACE
    if label.startswith("Metadaten "):
        # QuickTime-Schlüssel („Metadaten com.apple.quicktime.make“): wie die gleichnamigen ExifTool-Felder einstufen
        key = label[len("Metadaten "):]
        apple = key.startswith("com.apple.quicktime.")
        name = key.removeprefix("com.apple.quicktime.").replace(".", "").replace("-", "")
        risk, cat, _warning = classify("QuickTime", name)
        if risk or cat:
            return risk, cat
        if apple:
            return "", ""  # Kamera-Einstellungen von Apple (z. B. live-photo.auto)
    for words, risk, cat in _TEXT_KINDS:
        if any(w in label for w in words):
            return risk, cat
    return RISK_WARN, CAT_TEXT


def _flatten(blocks: list[formats.Block], depth: int, out: list, budget: list[int]) -> None:
    for blk in blocks:
        if budget[0] <= 0:
            return
        budget[0] -= 1
        count = f" ×{blk.count}" if blk.count > 1 else ""
        value = f"0x{blk.offset:X}, {human_size(blk.size)}" + (f" – {blk.info}" if blk.info else "")
        out.append(("  " * depth + blk.name + count, value, f"{blk.offset}:{blk.size}"))
        _flatten(blk.children, depth + 1, out, budget)


class Structure:
    name = "Struktur"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.size > 0

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        p = f.parsed
        if p is not None:
            rows: list = []
            budget = [MAX_FIELDS]
            _flatten(p.blocks, 0, rows, budget)
            for name, value, key in rows:
                r.add(GROUP, name, value, key=key)
            if budget[0] <= 0:
                r.add(GROUP, "…", "weitere Blöcke ausgelassen")
            for note in p.notes:
                r.add(GROUP, "Hinweis", note)
            for label, text in p.texts:
                if text:
                    risk, cat = text_kind(label, text)
                    r.add(GROUP_TEXTS, label, text, risk=risk, cat=cat)
            r.warnings += p.warnings
        if f.kind.kind in formats.ZIP_KINDS:
            self._zip_children(f, ctx, r)
        return r

    def _zip_children(self, f: FileInput, ctx: Context, r: AnalyzerResult) -> None:
        lim = ctx.options.limits
        extract = ctx.options.recurse and f.depth < lim.max_depth
        try:
            zf = zipfile.ZipFile(f.path)
        except ZIP_ERRORS:
            return
        from ..special.archive import _zip_extras, _zip_name  # hier, sonst Kreisimport

        with zf:
            doc = f.kind.family in _DOC_FAMILIES
            summarized = _SUMMARIZED.get(f.kind.kind, ())
            for zi in zf.infolist():
                if zi.is_dir() or (doc and (zi.filename.lower().endswith(_DOC_XML) or zi.filename == "mimetype")):
                    continue
                if summarized and zi.filename.lower().endswith(summarized):
                    continue
                origin = "ZIP-Eintrag"
                if doc and f.kind.family == "odf" and zi.filename.startswith("Versions/"):
                    origin = "OpenDocument: gespeicherte Version"  # vollständige frühere Fassung (VersionList.xml)
                if not extract:  # nur melden (Tiefenlimit)
                    if len(r.children) < lim.max_children:
                        r.children.append(EmbeddedItem(zi.filename, origin, zi.file_size))
                    continue
                if len(r.children) >= lim.max_children:
                    r.warnings.append(f"Nur die ersten {lim.max_children} ZIP-Einträge analysiert")
                    break
                if zi.flag_bits & 1:
                    r.add(GROUP, "Verschlüsselt", zi.filename)
                    continue
                if zi.file_size > lim.max_child_size or \
                        ctx.extracted_total + zi.file_size > lim.max_total_extracted:
                    r.add(GROUP, "Nicht entpackt (Limit)", f"{zi.filename} ({human_size(zi.file_size)})")
                    continue
                if zi.compress_size and zi.file_size / zi.compress_size > 1000 and zi.file_size > 50 * 1024 * 1024:
                    r.warnings.append(f"Verdächtig hohe Kompression bei {zi.filename} (ZIP-Bombe?) – übersprungen")
                    continue
                name = _zip_name(zi, _zip_extras(zi.extra))[0]  # macOS-Namen ohne UTF-8-Kennzeichen richtig
                dst = ctx.new_temp_path(name)
                try:
                    with zf.open(zi) as src, open(dst, "wb") as out:
                        copied = _copy_limited(src, out, zi.file_size)
                except ZIP_ERRORS as e:
                    r.add(GROUP, "Nicht entpackbar", f"{name}: {e}")
                    continue
                ctx.extracted_total += copied
                r.children.append(EmbeddedItem(name, origin, copied, path=dst))


def _copy_limited(src, out, declared: int) -> int:
    """Kopiert höchstens die angegebene Größe (+1 MB Spielraum); schützt vor falschen Größenangaben."""
    cap = declared + 1024 * 1024
    total = 0
    while total < cap:
        chunk = src.read(min(1024 * 1024, cap - total))
        if not chunk:
            break
        out.write(chunk)
        total += len(chunk)
    return total

