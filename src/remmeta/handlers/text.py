"""Textdateien bereinigen (PLAN.md Abschnitt 5.8): TXT, CSV, Markdown, Quellcode, JSON, Jupyter-Notebooks.

Textdateien haben keine eingebetteten Metadaten. Entfernt werden unsichtbare Zeichen (``core/invisible.py``) und bei
Notebooks die Zusatzangaben an Zellen und Dokument (Konto bei Google Colab, Ausführungszeiten). Sonst bleibt jedes
Byte gleich, auch Kodierung, Kennung am Dateianfang (BOM) und Zeilenenden. Zum Inhalt gibt es nur Hinweise.
"""

from __future__ import annotations

import codecs
import json
from pathlib import Path

from ..core import invisible
from ..core.detect import FileKind
from .base import HandlerResult, Options, Unsupported
from .docparts import USER_PATH
from .mp4boxes import telemetry

MAX_SIZE = 256 * 1024 * 1024
_BOMS = ((codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be"))
_CELL_KEEP = {"tags", "collapsed", "scrolled", "jupyter", "slideshow", "raw_mimetype", "format"}
_NB_KEEP = {"kernelspec", "language_info"}
_NB_UNREAD = ("Der Aufbau des Notebooks ließ sich nicht lesen: Zusatzangaben an den Zellen (z. B. Konto und "
              "Ausführungszeit) wurden nicht geprüft und bleiben.")


def _decode(data: bytes) -> tuple[bytes, str, str] | None:
    """(BOM, Kodierung, Text) oder None, wenn die Kodierung keine unsichtbaren Zeichen kennt (Windows-1252 …)."""
    for bom, enc in _BOMS:
        if data.startswith(bom):
            break
    else:
        bom, enc = b"", "utf-8"
    try:
        return bom, enc, data[len(bom):].decode(enc)
    except UnicodeDecodeError:
        return None


def _notebook(text: str, res: HandlerResult) -> str:
    try:
        nb = json.loads(text)
        if not isinstance(nb["nbformat"], int) or not isinstance(nb["cells"], list):
            raise ValueError("kein Notebook")
        cells = [c for c in nb["cells"] if isinstance(c, dict)]
    except (ValueError, KeyError, TypeError, RecursionError):
        res.warnings.append(_NB_UNREAD)
        return text
    changed = False
    meta = nb.get("metadata")
    if isinstance(meta, dict) and (gone := [k for k in meta if k not in _NB_KEEP]):
        nb["metadata"] = {k: v for k, v in meta.items() if k in _NB_KEEP}
        res.removed.append(f"Zusatzangaben am Notebook ({', '.join(gone)[:120]})")
        changed = True
    count = 0
    for c in cells:
        m = c.get("metadata")
        if isinstance(m, dict) and any(k not in _CELL_KEEP for k in m):
            c["metadata"] = {k: v for k, v in m.items() if k in _CELL_KEEP}
            count += 1
    if count:
        res.removed.append(f"Zusatzangaben an Zellen, z. B. Konto und Ausführungszeit ({count})")
        changed = True
    return json.dumps(nb, ensure_ascii=False, indent=1) + "\n" if changed else text


class TextHandler:
    name = "Text"

    def can_handle(self, kind: FileKind) -> bool:
        return kind.kind in ("text", "json")

    def clean(self, src: Path, dst: Path, opts: Options, *, kind: FileKind) -> HandlerResult:
        if src.stat().st_size > MAX_SIZE:
            raise Unsupported("Textdatei ist zu groß (mehr als 256 MB)")
        data = src.read_bytes()
        res = HandlerResult()
        decoded = _decode(data)
        if decoded is None:
            text = data.decode("cp1252", "replace")
            # In Windows-1252 u. Ä. gibt es keine unsichtbaren Zeichen; in beschädigtem UTF-8/UTF-16 schon
            if data.startswith(tuple(bom for bom, _ in _BOMS)) or \
                    invisible.strip(data.decode("utf-8", "replace").replace("\ufffd", "?"))[1].counts:
                res.warnings.append("Die Textkodierung ist beschädigt: Unsichtbare Zeichen ließen sich nicht entfernen, "
                                    "der Text ist unverändert.")
            if src.suffix.lower() == ".ipynb":
                res.warnings.append(_NB_UNREAD)
        else:
            bom, enc, text = decoded
            new = _notebook(text, res) if src.suffix.lower() == ".ipynb" else text
            new, found = invisible.strip(new, json=kind.kind == "json")
            res.removed += [f"{name} ({n})" for name, n in found.counts.items()]
            for msg in found.messages[:5]:
                res.removed.append(f"Versteckter Text aus unsichtbaren Zeichen: „{msg[:200]}“")
            if found.direction_kept:
                res.warnings.append("Der Text enthält unsichtbare Zeichen für die Schreibrichtung. Sie bleiben, weil "
                                    "Hebräisch oder Arabisch sie brauchen kann.")
            if found.rare_spaces:
                res.warnings.append(f"Der Text enthält ungewöhnliche Leerzeichen ({found.rare_spaces}). Sie bleiben, "
                                    "weil sie sichtbar sind; sie können aber als Markierung dienen.")
            if new != text:
                data = bom + new.encode(enc, "surrogatepass")
        if USER_PATH.search(text):
            res.warnings.append("Der Text nennt Dateipfade (bitte prüfen, ob ein Benutzername darin steht).")
        if src.suffix.lower() in (".srt", ".vtt", ".ass", ".ssa", ".sub") and telemetry([data[:65536]]):
            res.warnings.append("Die Untertitel enthalten offenbar Ort oder Uhrzeit der Aufnahme. Sie gehören zum "
                                "Inhalt und bleiben.")
        dst.write_bytes(data)
        return res
