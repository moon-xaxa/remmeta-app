"""Gemeinsames für Office- und OpenDocument-Dateien: XML lesen/schreiben, eingebettete Dateien bereinigen, Bericht."""

from __future__ import annotations

import re
import struct
import tempfile
from collections import Counter
from pathlib import Path

from ..core.detect import detect
from .base import CleanError, HandlerResult, Options, Unsupported

MAX_NESTING = 4

# Pfad auf dem Rechner des Verfassers (nennt meist den Benutzernamen)
USER_PATH = re.compile(r"(?i)(?:(?<![a-z])[a-z]:[\\/]|file:/|\\\\[\w.-]+\\|(?<![\w/.])/(?:users|home)/)")
# Dateiname eines Bildes (IMG_20240101.jpg), den Office beim Einfügen als Namen oder Beschreibung übernimmt
IMAGE_NAME = re.compile(r"(?i)[^\r\n]{1,300}\.(?:jpe?g|jfif|png|gif|bmp|tiff?|webp|heic|heif|avif|svg|emf|wmf|"
                        r"mp4|mov|m4v|mp3|wav|m4a|pdf)")


def parse(data: bytes, name: str):
    from lxml import etree

    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True, remove_comments=True,
                             remove_pis=False)
    try:
        return etree.fromstring(data, parser)
    except etree.XMLSyntaxError as e:
        raise CleanError(f"Datei beschädigt: {name} ist kein gültiges XML ({e})") from e


def serialize(root) -> bytes:
    from lxml import etree

    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def local(el) -> str:
    """Name ohne Namensraum ("" bei Verarbeitungsanweisungen)."""
    tag = el.tag
    return tag.rpartition("}")[2] if isinstance(tag, str) else ""


def space(el) -> str:
    tag = el.tag
    return tag[1:].partition("}")[0] if isinstance(tag, str) and tag[:1] == "{" else ""


def remove(el) -> None:
    """Element samt Inhalt entfernen; der Text dahinter bleibt."""
    parent = el.getparent()
    if parent is None:
        return
    if el.tail:
        prev = el.getprevious()
        if prev is not None:
            prev.tail = (prev.tail or "") + el.tail
        else:
            parent.text = (parent.text or "") + el.tail
    parent.remove(el)


def unwrap(el) -> None:
    """Element durch seinen Inhalt ersetzen."""
    parent = el.getparent()
    at = parent.index(el)
    for child in reversed(list(el)):
        parent.insert(at, child)
    remove(el)


class Notes:
    """Was entfernt wurde (mit Anzahl) und welche Hinweise es gibt."""

    def __init__(self) -> None:
        self.gone: Counter[str] = Counter()
        self.hints: dict[str, None] = {}
        self.paths: dict[str, None] = {}

    def drop(self, label: str, n: int = 1) -> None:
        if n:
            self.gone[label] += n

    def hint(self, text: str) -> None:
        self.hints[text] = None

    def merge(self, other: HandlerResult, label: str) -> None:
        if other.removed:
            self.drop(label)
        for w in other.warnings:
            self.hint(w)

    def result(self) -> HandlerResult:
        res = HandlerResult([f"{k} ({n})" if n > 1 else k for k, n in self.gone.items()], list(self.hints))
        if self.paths:
            shown = "; ".join(p[:120] for p in self.paths)
            res.warnings.append(f"Verknüpfungen oder Links nennen Dateipfade (bitte prüfen): {shown[:400]}")
        return res


def clean_picture_name(el, notes: Notes, *, macros: bool = False) -> None:
    """``name``/``descr``/``title`` eines Bildes: Dateinamen und Pfade entfernen, echte Beschreibungen behalten."""
    for attr in ("descr", "title"):
        v = el.get(attr)
        if v and (USER_PATH.search(v) or IMAGE_NAME.fullmatch(v.strip())):
            del el.attrib[attr]
            notes.drop("Dateinamen eingefügter Bilder")
    v = el.get("name")
    if v and not macros and (USER_PATH.search(v) or IMAGE_NAME.fullmatch(v.strip())):
        el.set("name", "Bild")
        notes.drop("Dateinamen eingefügter Bilder")


def blank_emf(data: bytes) -> bytes:
    """EMF: Beschreibung im Kopf (Programm und Titel der Grafik) mit Nullen überschreiben."""
    if len(data) < 88 or data[:4] != b"\x01\0\0\0" or data[40:44] != b" EMF":
        return data
    n, off = struct.unpack_from("<II", data, 60)
    end = off + 2 * n
    if not n or off < 88 or end > len(data) or end > struct.unpack_from("<I", data, 4)[0]:
        return data
    return data[:off] + b"\0" * (end - off) + data[end:]


def clean_embedded(data: bytes, name: str, opts: Options, notes: Notes, depth: int) -> bytes:
    """Eingebettete Datei (Bild, Video, Ton, Excel-Tabelle hinter einem Diagramm …) mit dem passenden Handler
    bereinigen. Geht das nicht, bleibt sie unverändert und der Bericht sagt es."""
    from . import handler_for
    from .odf import OdfHandler
    from .ooxml import OoxmlHandler

    short = name.rpartition("/")[2]
    ext = Path(short).suffix.lower()
    if data[40:44] == b" EMF":
        new = blank_emf(data)
        if new != data:
            notes.drop("Beschreibung in eingebetteten Grafiken (EMF)")
        return new
    if ext in (".wmf", ".svm") or not data:
        return data  # nur Zeichenbefehle, keine Textfelder für Angaben
    with tempfile.TemporaryDirectory(prefix="remmeta-teil-") as td:
        src = Path(td) / f"ein{ext if re.fullmatch(r'[.][a-z0-9]{1,5}', ext) else ''}"
        src.write_bytes(data)
        kind = detect(src)
        handler = handler_for(kind)
        what = f"„{short}“ ({kind.label})"
        if handler is None or (depth >= MAX_NESTING and isinstance(handler, (OdfHandler, OoxmlHandler))):
            notes.hint(f"Eingebettete Datei {what} wurde nicht geprüft und kann eigene Angaben enthalten.")
            return data
        dst = Path(td) / f"aus.{kind.extensions[0] if kind.extensions else 'bin'}"
        try:
            if isinstance(handler, (OdfHandler, OoxmlHandler)):
                res = handler.clean(src, dst, opts, kind=kind, depth=depth + 1)
            else:
                res = handler.clean(src, dst, opts, kind=kind)
        except Unsupported:
            notes.hint(f"Eingebettete Datei {what} wurde nicht geprüft und kann eigene Angaben enthalten.")
            return data
        except CleanError as e:
            notes.hint(f"Eingebettete Datei {what} ließ sich nicht bereinigen und bleibt unverändert: {e}")
            return data
        label = {"image": "Metadaten in eingebetteten Bildern (Ort, Gerät, Zeit …)",
                 "video": "Metadaten in eingebetteten Videos oder Tönen",
                 "audio": "Metadaten in eingebetteten Videos oder Tönen"}.get(
                     kind.family, "Metadaten in eingebetteten Dokumenten")
        notes.merge(res, label)
        return dst.read_bytes()
