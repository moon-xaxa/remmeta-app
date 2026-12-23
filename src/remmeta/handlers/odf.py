"""OpenDocument bereinigen (ODT, ODS, ODP, ODG; PLAN.md Abschnitt 5.5) in reinem Python mit lxml.

Übernommen werden nur Teile, die zum Inhalt gehören (Positivliste); ``meta.xml``, Vorschaubild, gespeicherte Versionen,
Signaturen und persönliche Menüs fallen weg. Änderungen gelten als angenommen: Gelöschter Text steht in OpenDocument
nur im Änderungsprotokoll und verschwindet mit ihm.
"""

from __future__ import annotations

import re
from pathlib import Path

from ..core.detect import FileKind
from . import ziputil
from .base import CleanError, HandlerResult, Options, Unsupported
from .docparts import IMAGE_NAME, USER_PATH, Notes, clean_embedded, local, parse, remove, serialize

_MANIFEST = "META-INF/manifest.xml"
_KEEP = re.compile(r"(?:(?:Object [^/]+|ObjBFFF[^/]*|[^/]+)/)?(?:content|styles|settings)\.xml|"
                   r"(?:Object [^/]+/)?(?:Pictures|media|Media|ObjectReplacements|Fonts|Basic|Scripts|Dialogs)/.+|"
                   r"Object [^/]+")
_DROPPED = {"meta.xml": "Dokumenteigenschaften (Autor, zuletzt bearbeitet von, Zeiten, Titel)",
            "Thumbnails/": "Vorschaubild des Dokuments", "Versions/": "Gespeicherte frühere Versionen",
            "VersionList.xml": "Gespeicherte frühere Versionen", "manifest.rdf": "Zusatzangaben (RDF)",
            "Configurations2/": "Persönliche Menüs und Symbolleisten"}
_SETTINGS = {"PrinterName": "Druckereinstellungen (Druckername)", "PrinterSetup": "Druckereinstellungen (Druckername)",
             "Rsid": "Kennungen der Bearbeitungssitzungen (rsid)", "RsidRoot": "Kennungen der Bearbeitungssitzungen (rsid)",
             "CurrentDatabaseDataSource": "Seriendruck-Datenquelle", "CurrentDatabaseCommand": "Seriendruck-Datenquelle"}


class OdfHandler:
    name = "OpenDocument"

    def can_handle(self, kind: FileKind) -> bool:
        return kind.kind in ("odt", "ods", "odp", "odg")

    def clean(self, src: Path, dst: Path, opts: Options, *, kind: FileKind, depth: int = 0) -> HandlerResult:
        parts = ziputil.read(src)
        notes = Notes()
        if b"encryption-data" in parts.get(_MANIFEST, b""):
            raise Unsupported("Passwortgeschützte Datei: bitte zuerst ohne Passwort speichern")
        if "content.xml" not in parts or "mimetype" not in parts:
            raise CleanError("Datei beschädigt: Inhalt (content.xml) fehlt")
        out: dict[str, bytes] = {}
        for name, data in parts.items():
            if name in ("mimetype", _MANIFEST):
                continue
            if not _KEEP.fullmatch(name):
                _note_dropped(name, notes)
                continue
            if name.endswith(".xml") and not name.startswith(("Pictures/", "media/", "Media/")):
                root = parse(data, name)
                _xml(root, name, notes)
                out[name] = serialize(root)
            elif name.startswith(("Fonts/", "Scripts/", "Basic/", "Dialogs/")):
                out[name] = data
            elif re.fullmatch(r"(?:Object [^/]+/)?ObjectReplacements/.+", name):
                out[name] = data if data[:6] == b"VCLMTF" else clean_embedded(data, name, opts, notes, depth)
            elif data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
                notes.hint(f"Eingebettetes Objekt „{name.rpartition('/')[2]}“ lässt sich nicht bereinigen und bleibt; es kann "
                           "eigene Angaben enthalten.")
                out[name] = data
            else:
                out[name] = clean_embedded(data, name, opts, notes, depth)
        if any(n.startswith(("Basic/", "Scripts/")) for n in out):
            notes.hint("Die Datei enthält Makros. Sie bleiben unverändert und können Namen oder Pfade enthalten.")
        out["mimetype"] = parts["mimetype"].strip()
        if _MANIFEST in parts:
            out[_MANIFEST] = _manifest(parts[_MANIFEST], set(out))
        ziputil.write(dst, out, first=("mimetype",), stored=("mimetype",))
        return notes.result()


def _note_dropped(name: str, notes: Notes) -> None:
    base = name.rpartition("/")[2]
    if name.startswith("META-INF/"):
        notes.drop("Digitale Signatur")
        notes.hint("Das Dokument war digital signiert. Die Signatur wurde entfernt (sie enthält den Namen und wäre ungültig).")
        return
    label = next((v for k, v in _DROPPED.items() if name.startswith(k) or k == base), None)
    if label is None:
        notes.drop("Nicht verwendete Teile im Paket")
    elif label not in notes.gone:
        notes.drop(label)


def _manifest(data: bytes, names: set[str]) -> bytes:
    root = parse(data, _MANIFEST)
    for el in list(root):
        path = next((v for k, v in el.attrib.items() if k.endswith("}full-path")), "")
        folder = path.endswith("/") and (path == "/" or any(n.startswith(path) for n in names))
        if not folder and path not in names:
            remove(el)
    return serialize(root)


def _xml(root, name: str, notes: Notes) -> None:
    changes = comments = 0
    for el in list(root.iter()):
        tag = local(el)
        if tag == "tracked-changes":
            changes += sum(local(c) in ("changed-region", "cell-content-change", "insertion", "deletion", "movement")
                           for c in el)
            remove(el)
            continue
        if tag in ("change", "change-start", "change-end"):
            remove(el)
            continue
        if tag in ("annotation", "annotation-end"):
            comments += tag == "annotation"
            remove(el)
            continue
        if tag == "meta" and name.rpartition("/")[2] in ("content.xml", "styles.xml"):
            remove(el)
            continue
        if tag in ("creator", "date") and "purl.org/dc/" in el.tag:
            remove(el)
            continue
        if tag == "config-item":
            key = next((v for k, v in el.attrib.items() if k.endswith("}name")), "")
            if label := _SETTINGS.get(key):
                if (el.text or "").strip() and label not in notes.gone:
                    notes.drop(label)
                remove(el)
                continue
        for key, value in list(el.attrib.items()):
            a = key.rpartition("}")[2]
            if a in ("rsid", "paragraph-rsid"):
                del el.attrib[key]
            elif a == "href" and USER_PATH.search(value):
                notes.paths[value] = None
            elif a == "name" and tag in ("frame", "image") and IMAGE_NAME.fullmatch(value):
                el.set(key, "Bild")
                notes.drop("Dateinamen eingefügter Bilder")
        if tag in ("title", "desc") and "drawing" not in el.tag and (t := (el.text or "").strip()) and \
                (IMAGE_NAME.fullmatch(t) or USER_PATH.search(t)):
            el.text = None
            notes.drop("Dateinamen eingefügter Bilder")
    if changes:
        notes.drop("Nachverfolgte Änderungen", changes)
        notes.hint("Nachverfolgte Änderungen wurden angenommen: Eingefügtes bleibt, Gelöschtes ist weg.")
    notes.drop("Kommentare", comments)
