"""Word, Excel und PowerPoint bereinigen (OOXML; PLAN.md Abschnitt 5.4) in reinem Python mit lxml.

Das Paket wird neu aufgebaut: Von der Wurzel aus werden nur Teile übernommen, auf die eine Beziehung zeigt, die
bleiben darf. Dokumenteigenschaften, Kommentare, Autorenlisten, Druckereinstellungen, SharePoint-Daten, Signaturen
usw. fallen mit ihrer Beziehung weg; ``[Content_Types].xml`` und alle ``.rels`` werden passend neu geschrieben, sonst
meldet Office „Datei beschädigt“. Nachverfolgte Änderungen in Word werden angenommen (der Endstand bleibt).

Tags werden über den Namen ohne Namensraum verglichen: Word schreibt je nach Einstellung „Transitional“- oder
„Strict“-Namensräume.
"""

from __future__ import annotations

import posixpath
import re
from pathlib import Path
from urllib.parse import unquote

from ..core.detect import FileKind
from . import ziputil
from .base import CleanError, HandlerResult, Options, Unsupported
from .docparts import (USER_PATH, Notes, clean_embedded, clean_picture_name, local, parse, remove, serialize, space,
                       unwrap)

_CT = "[Content_Types].xml"
_CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"

# Beziehungen, die wegfallen (letzter Teil des Beziehungstyps, klein) → Bezeichnung im Bericht
_DROP = {
    "core-properties": "Dokumenteigenschaften (Autor, zuletzt bearbeitet von, Zeiten, Titel)",
    "extended-properties": "Programmangaben (Firma, Vorlage, Bearbeitungszeit)",
    "custom-properties": "Eigene Dokumenteigenschaften",
    "thumbnail": "Vorschaubild des Dokuments",
    "customxml": "SharePoint- und Zusatzdaten (customXml)",
    "customxmlprops": "SharePoint- und Zusatzdaten (customXml)",
    "origin": "Digitale Signatur", "signature": "Digitale Signatur",
    "comments": "Kommentare", "commentsextended": "Kommentare", "commentsids": "Kommentare",
    "commentsextensible": "Kommentare", "threadedcomment": "Kommentare", "documenttasks": "Kommentare",
    "people": "Liste der Bearbeiter", "person": "Liste der Bearbeiter", "commentauthors": "Liste der Bearbeiter",
    "authors": "Liste der Bearbeiter", "usernames": "Liste der Bearbeiter",
    "revisionheaders": "Änderungsprotokoll", "revisionlog": "Änderungsprotokoll", "changesinfo": "Änderungsprotokoll",
    "revisioninfo": "Änderungsprotokoll",
    "printersettings": "Druckereinstellungen (Druckername)",
    "attachedtemplate": "Pfad der Dokumentvorlage",
    "mailmergesource": "Seriendruck-Datenquelle", "mailmergeheadersource": "Seriendruck-Datenquelle",
    "recipientdata": "Seriendruck-Datenquelle",
    "tags": "Zusatzdaten von Add-ins", "customproperty": "Zusatzdaten von Add-ins",
    "classificationlabels": "Vertraulichkeits-Kennzeichnung der Firma",
    "vbaprojectsignature": "Signatur der Makros", "vbaprojectsignatureagile": "Signatur der Makros",
    "vbaprojectsignaturev3": "Signatur der Makros",
}
_ROOT_KEEP = {"officedocument", "extensibility"}  # an der Wurzel bleibt nur das Dokument selbst (und Menüband-Anpassung)

_CHANGES = {"rPrChange", "pPrChange", "sectPrChange", "tblPrChange", "tblGridChange", "trPrChange", "tcPrChange",
            "tblPrExChange", "numberingChange"}
_RANGES = {"moveFromRangeStart", "moveFromRangeEnd", "moveToRangeStart", "moveToRangeEnd", "customXmlInsRangeStart",
           "customXmlInsRangeEnd", "customXmlDelRangeStart", "customXmlDelRangeEnd", "customXmlMoveFromRangeStart",
           "customXmlMoveFromRangeEnd", "customXmlMoveToRangeStart", "customXmlMoveToRangeEnd"}
_SETTINGS = {"attachedTemplate": "Pfad der Dokumentvorlage", "docVars": "Dokumentvariablen",
             "mailMerge": "Seriendruck-Datenquelle", "rsids": "Kennungen der Bearbeitungssitzungen (rsid)",
             "docId": "Kennung des Dokuments"}
# Kommt nichts davon in einem Excel-Teil vor, gibt es dort nichts zu entfernen
_XL_WORK = re.compile(rb"absPath|revisionPtr|custom(?:Workbook|Sheet)Views|webPublishItems|fileSharing|refreshed|cNvPr|"
                      rb"<!--|<connections|<(?:\w+:)?workbook\b|imagedata|^\xff\xfe|^\xfe\xff")
_WORD = re.compile(r"wordprocessingml|/office/word/")
_PKG = {"docx": "word", "docm": "word", "xlsx": "xl", "xlsm": "xl", "pptx": "ppt", "pptm": "ppt"}


class OoxmlHandler:
    name = "Office"

    def can_handle(self, kind: FileKind) -> bool:
        return kind.kind in _PKG

    def clean(self, src: Path, dst: Path, opts: Options, *, kind: FileKind, depth: int = 0) -> HandlerResult:
        parts = ziputil.read(src)
        if _CT not in parts:
            raise CleanError("Datei beschädigt: Inhaltsverzeichnis des Pakets fehlt")
        notes = Notes()
        out = _Package(parts, _PKG[kind.kind], opts, notes, depth, macros=kind.kind.endswith("m")).run()
        ziputil.write(dst, out, first=(_CT, "_rels/.rels"))
        _verify(dst)
        return notes.result()


def _rels_name(part: str) -> str:
    folder, _, name = part.rpartition("/")
    return f"{folder}/_rels/{name}.rels" if folder else f"_rels/{name}.rels"


def _rel_type(rel) -> str:
    return (rel.get("Type") or "").rstrip("/").rpartition("/")[2].lower()


class _Package:
    def __init__(self, parts: dict[str, bytes], app: str, opts: Options, notes: Notes, depth: int, *, macros: bool):
        self.parts, self.app, self.opts, self.notes, self.depth, self.macros = parts, app, opts, notes, depth, macros
        self.lower = {n.lower(): n for n in parts}  # Office vergleicht Teilnamen ohne Groß/Klein
        self.out: dict[str, bytes] = {}
        self.types = self._content_types()

    # --- Paket ----------------------------------------------------------------------------------------------

    def _content_types(self) -> dict[str, str]:
        """Teilname (klein) bzw. ".endung" → Inhaltstyp."""
        types: dict[str, str] = {}
        for el in parse(self.parts[_CT], _CT):
            if local(el) == "Default":
                types["." + (el.get("Extension") or "").lower()] = el.get("ContentType") or ""
            elif local(el) == "Override":
                types[unquote(el.get("PartName") or "").lstrip("/").lower()] = el.get("ContentType") or ""
        return types

    def type_of(self, part: str) -> str:
        return self.types.get(part.lower()) or self.types.get("." + part.rpartition(".")[2].lower(), "")

    def run(self) -> dict[str, bytes]:
        todo = self._relations("")
        if not todo:
            raise CleanError("Datei beschädigt: Hauptdokument nicht gefunden")
        if any(p.endswith(".bin") and "/workbook" in p.lower() for p in todo):
            raise Unsupported("Binäre Excel-Arbeitsmappe (XLSB) wird nicht unterstützt")
        seen = set(todo)
        while todo:
            part = todo.pop()
            self.dropped: set[str] = set()  # entfallene Beziehungs-IDs dieses Teils
            for target in self._relations(part):
                if target not in seen:
                    seen.add(target)
                    todo.append(target)
            self.out[part] = self._part(part)
        unused = [n for n in self.parts if n not in self.out and n != _CT and not n.lower().endswith(".rels")
                  and n not in self.dropped_parts]
        self.notes.drop("Nicht verwendete Teile im Paket", len(unused))
        self._write_types()
        self._hints()
        return self.out

    @property
    def dropped_parts(self) -> set[str]:
        """Teile, die schon unter eigener Bezeichnung im Bericht stehen (samt dem, was nur an ihnen hängt)."""
        if not hasattr(self, "_dropped_parts"):
            self._dropped_parts: set[str] = set()
        return self._dropped_parts

    def _relations(self, part: str) -> list[str]:
        """Beziehungen eines Teils filtern und neu schreiben. Rückgabe: Ziele im Paket, die bleiben."""
        name = _rels_name(part)
        real = self.lower.get(name.lower())
        if real is None:
            return []
        root = parse(self.parts[real], real)
        keep: list[str] = []
        for rel in list(root):
            if local(rel) != "Relationship":
                remove(rel)
                continue
            kind, target = _rel_type(rel), rel.get("Target") or ""
            external = (rel.get("TargetMode") or "").lower() == "external"
            inside = None if external else self._resolve(part, target)
            label = _DROP.get(kind)
            if label is None and not part and kind not in _ROOT_KEEP:
                label = "Zusatzangaben am Paket"
            if label is None and kind == "vmldrawing" and inside and self._only_notes(inside):
                label = "Kommentare"
            if label is None and not external and inside is None:
                label = ""  # Verweis ins Leere: weglassen, ohne ihn zu melden
            if label is not None:
                if label:
                    self._drop_part(inside, label, kind)
                if part:
                    self.dropped.add(rel.get("Id") or "")
                remove(rel)
                continue
            if external:
                if USER_PATH.search(unquote(target)):
                    self.notes.paths[unquote(target)] = None
            else:
                keep.append(inside)
        root.text = None
        for rel in root:
            rel.tail = None
        if len(root):
            self.out[name] = serialize(root)
        return keep

    def _drop_part(self, part: str | None, label: str, kind: str) -> None:
        if part is None or part not in self.dropped_parts:
            self.notes.drop(label)
        if part is None:
            return
        if kind in ("customxml",):
            data = self.parts[part]
            if b"officeDocument/2006/bibliography" in data and data.count(b"Source>") > 0:
                self.notes.hint("Die Liste der Literaturquellen wurde entfernt. Zitate und Verzeichnis bleiben als Text, "
                                "lassen sich aber nicht mehr aktualisieren.")
            if b"DataMashup" in data:
                self.notes.hint("Power-Query-Abfragen wurden entfernt. Die Werte bleiben, lassen sich aber nicht mehr "
                                "aktualisieren.")
        if kind in ("origin", "signature"):
            self.notes.hint("Das Dokument war digital signiert. Die Signatur wurde entfernt (sie enthält den Namen und wäre "
                            "ungültig).")
        stack = [part]
        while stack:  # auch alles, was nur an diesem Teil hängt
            p = stack.pop()
            if p in self.dropped_parts:
                continue
            self.dropped_parts.add(p)
            real = self.lower.get(_rels_name(p).lower())
            if real:
                for rel in parse(self.parts[real], real):
                    if (rel.get("TargetMode") or "").lower() != "external" and \
                            (t := self._resolve(p, rel.get("Target") or "")):
                        stack.append(t)

    def _resolve(self, part: str, target: str) -> str | None:
        target = unquote(target.partition("#")[0]).replace("\\", "/")
        if not target:
            return None
        path = target if target.startswith("/") else posixpath.join(posixpath.dirname("/" + part), target)
        return self.lower.get(posixpath.normpath(path).lstrip("/").lower())

    def _write_types(self) -> None:
        from lxml import etree

        root = etree.Element(f"{{{_CT_NS}}}Types", nsmap={None: _CT_NS})
        exts = {n.rpartition(".")[2].lower() for n in self.out if "." in n.rpartition("/")[2]}
        for ext in sorted(exts):
            if t := self.types.get("." + ext):
                etree.SubElement(root, f"{{{_CT_NS}}}Default", Extension=ext, ContentType=t)
        for part in sorted(self.out):
            if t := self.types.get(part.lower()):
                etree.SubElement(root, f"{{{_CT_NS}}}Override", PartName="/" + part, ContentType=t)
        self.out[_CT] = serialize(root)

    # --- einzelne Teile -------------------------------------------------------------------------------------

    def _part(self, part: str) -> bytes:
        data, kind, low = self.parts[part], self.type_of(part), part.lower()
        if low.endswith(".vml"):
            return self._vml(data, part)
        if kind.endswith("+xml") and not kind.startswith("image/") or kind in ("application/xml", "text/xml") \
                or low.endswith(".xml"):
            if self.app == "xl" and not self.dropped and not _XL_WORK.search(data):
                return data  # große Tabellen: nichts zu tun, unverändert übernehmen statt minutenlang umbauen
            root = parse(data, part)
            self._xml(root, part)
            return serialize(root)
        if low.endswith(".bin") or "oleobject" in kind.lower() or data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            if "vbaproject" in low:
                self.notes.hint("Die Datei enthält Makros. Sie bleiben unverändert und können Namen oder Pfade enthalten.")
            else:
                self.notes.hint(f"Eingebettetes Objekt „{part.rpartition('/')[2]}“ lässt sich nicht bereinigen und bleibt; es "
                                "kann eigene Angaben enthalten.")
            return data
        if "/fonts/" in low or low.endswith((".odttf", ".fntdata", ".ttf")):
            return data
        return clean_embedded(data, part, self.opts, self.notes, self.depth)

    def _only_notes(self, part: str) -> bool:
        """VML-Zeichnung, die nur die Kästchen von Excel-Kommentaren enthält."""
        data = self.parts[part]
        n = len(re.findall(rb"ObjectType\s*=\s*[\"']", data))
        return n > 0 and n == len(re.findall(rb"ObjectType\s*=\s*[\"']Note[\"']", data)) and \
            not re.search(rb"<(?:\w+:)?imagedata\b", data)

    def _vml(self, data: bytes, part: str) -> bytes:
        try:
            root = parse(data, part)
        except CleanError:  # Excel schreibt mitunter HTML-artiges VML (<br> ohne Ende)
            self.notes.hint(f"Zeichnung „{part.rpartition('/')[2]}“ ließ sich nicht prüfen und bleibt unverändert.")
            return data
        for el in list(root.iter()):
            if local(el) == "ClientData" and el.get("ObjectType") == "Note" and el.getparent() is not None:
                remove(el.getparent())
                self.notes.drop("Kommentare")
        self._common(root)
        return serialize(root)

    def _xml(self, root, part: str) -> None:
        self._unlink(root)
        if self.app == "word" or _WORD.search(space(root)):
            self._word(root)
        elif self.app == "xl":
            self._excel(root)
        self._common(root)

    def _unlink(self, root) -> None:
        """Verweise auf entfallene Beziehungen entfernen (z. B. ``legacyDrawing r:id``)."""
        if not self.dropped:
            return
        for el in list(root.iter()):
            for key, value in list(el.attrib.items()):
                if value not in self.dropped or "relationships" not in key.partition("}")[0]:
                    continue
                if local(el) == "pageSetup":
                    del el.attrib[key]
                    continue
                parent = el.getparent()
                if parent is None:
                    del el.attrib[key]
                    continue
                remove(el)
                while parent is not None and not len(parent) and local(parent) in ("ext", "extLst", "custDataLst",
                                                                                       "customProperties"):
                    el, parent = parent, parent.getparent()
                    if parent is not None:
                        remove(el)
                break

    def _common(self, root) -> None:
        for el in root.iter():
            name = local(el)
            if name in ("cNvPr", "docPr"):
                clean_picture_name(el, self.notes, macros=self.macros)
            elif name == "imagedata":  # VML: o:title = Dateiname
                for key in [k for k in el.attrib if k.endswith("}title") or k == "title"]:
                    if el.get(key):
                        del el.attrib[key]
                        self.notes.drop("Dateinamen eingefügter Bilder")
            elif name in ("instrText", "fldSimple"):
                text = el.text or "" if name == "instrText" else " ".join(el.attrib.values())
                if USER_PATH.search(text):
                    self.notes.paths[text.strip()] = None

    # --- Word -----------------------------------------------------------------------------------------------

    def _word(self, root) -> None:
        if local(root) == "settings":
            for el in list(root):
                if label := _SETTINGS.get(local(el)):
                    remove(el)
                    self.notes.drop(label)
        self._accept(root)
        rsid = 0
        perms: set[str] = set()
        for el in list(root.iter()):
            name = local(el)
            if name in ("commentRangeStart", "commentRangeEnd", "annotationRef"):
                remove(el)
                continue
            if name == "commentReference":
                run = el.getparent()
                remove(el)
                if run is not None and all(local(c) == "rPr" for c in run):
                    remove(run)
                continue
            if name == "dataBinding":  # sonst ersetzt Word den Text durch die (jetzt leeren) Dokumenteigenschaften
                remove(el)
                continue
            if name == "permStart" and any(k.rpartition("}")[2] == "ed" for k in el.attrib):
                perms.add(next((v for k, v in el.attrib.items() if k.rpartition("}")[2] == "id"), ""))
                remove(el)
                self.notes.drop("Bearbeitungsrechte einzelner Personen")
                continue
            for key in list(el.attrib):
                a = key.rpartition("}")[2]
                if a.startswith("rsid") or a in ("paraId", "textId"):
                    del el.attrib[key]
                    rsid += a.startswith("rsid")
                elif a in ("author", "initials") and "wordprocessingml" in key:
                    el.set(key, "")
        if perms:
            for el in list(root.iter()):
                if local(el) == "permEnd" and any(v in perms for k, v in el.attrib.items() if k.endswith("}id")):
                    remove(el)
        if rsid and "Kennungen der Bearbeitungssitzungen (rsid)" not in self.notes.gone:
            self.notes.drop("Kennungen der Bearbeitungssitzungen (rsid)")

    def _accept(self, root) -> None:
        """Nachverfolgte Änderungen annehmen: Eingefügtes bleibt, Gelöschtes fällt weg."""
        n = 0
        merge = []
        for el in list(root.iter()):
            name = local(el)
            if name in _RANGES:
                remove(el)
            elif name in _CHANGES or name in ("cellIns", "cellMerge"):
                n += 1
                remove(el)
            elif name in ("ins", "moveTo", "del", "moveFrom", "cellDel"):
                if "wordprocessingml" not in space(el):
                    continue
                parent = el.getparent()
                if parent is None:
                    continue
                n += 1
                where = local(parent)
                gone = name in ("del", "moveFrom", "cellDel")
                if where in ("rPr", "ctrlPr"):
                    outer = parent.getparent()
                    if gone and where == "rPr" and outer is not None and local(outer) == "pPr":
                        merge.append(outer.getparent())
                    remove(el)
                elif where in ("trPr", "tcPr"):
                    target = parent.getparent() if gone else el
                    if target is not None:
                        remove(target)
                elif gone:
                    remove(el)
                else:
                    unwrap(el)
        for p in merge:
            self._merge(p)
        if not n:
            return
        for el in list(root.iter()):  # leere Zeilen/Tabellen weg, jede Zelle braucht einen Absatz
            name = local(el)
            if name == "tr" and not any(local(c) in ("tc", "sdt", "customXml") for c in el) or \
                    name == "tbl" and not any(local(c) in ("tr", "sdt", "customXml") for c in el.iterdescendants()):
                if "wordprocessingml" in space(el):
                    remove(el)
            elif name == "tc" and "wordprocessingml" in space(el) and (not len(el) or local(el[-1]) not in ("p", "sdt")):
                el.append(el.makeelement(f"{{{space(el)}}}p"))
        self.notes.drop("Nachverfolgte Änderungen", n)
        self.notes.hint("Nachverfolgte Änderungen wurden angenommen: Eingefügtes bleibt, Gelöschtes ist weg.")

    @staticmethod
    def _merge(p) -> None:
        """Gelöschte Absatzmarke: Inhalt an den Anfang des nächsten Absatzes ziehen."""
        if p is None or p.getparent() is None or local(p) != "p":
            return
        content = [c for c in p if local(c) != "pPr"]
        if any(local(x) == "sectPr" for x in p.iter()):
            return
        nxt = p.getnext()
        if nxt is not None and local(nxt) == "p":
            at = 1 if len(nxt) and local(nxt[0]) == "pPr" else 0
            for c in reversed(content):
                nxt.insert(at, c)
            remove(p)
        elif not content and any(local(s) == "p" for s in p.itersiblings(preceding=True)) and \
                local(p.getparent()) != "tc":
            remove(p)

    # --- Excel ----------------------------------------------------------------------------------------------

    def _excel(self, root) -> None:
        kind = local(root)
        if kind == "pivotCacheDefinition":
            for key in ("refreshedBy", "refreshedDate", "refreshedDateIso"):
                if key in root.attrib:
                    del root.attrib[key]
                    if key == "refreshedBy":
                        self.notes.drop("Name in Pivot-Tabellen (aktualisiert von)")
        if kind == "connections" and len(root):
            self.notes.hint("Die Arbeitsmappe hat Datenverbindungen. Sie bleiben und können Server, Pfade oder Benutzernamen "
                            "enthalten.")
        if kind not in ("workbook", "worksheet", "chartsheet", "dialogsheet"):
            return
        for el in list(root.iter()):
            name = local(el)
            if name == "absPath":
                outer = el
                while (up := outer.getparent()) is not None and local(up) in ("Choice", "AlternateContent"):
                    outer = up
                remove(outer)
                self.notes.drop("Speicherort der Arbeitsmappe (Pfad mit Benutzername)")
            elif name == "revisionPtr":
                remove(el)
            elif name in ("customWorkbookViews", "customSheetViews", "webPublishItems"):
                remove(el)
                self.notes.drop("Persönliche Ansichten (mit Namen)" if name != "webPublishItems" else "Pfade der Webseiten")
            elif name == "fileSharing" and "userName" in el.attrib:
                del el.attrib["userName"]
                self.notes.drop("Name beim Schreibschutz")
        hidden = [el for el in root.iter() if local(el) == "sheet" and el.get("state") in ("hidden", "veryHidden")]
        if hidden:
            self.notes.hint("Die Arbeitsmappe hat ausgeblendete Blätter. Ihr Inhalt bleibt: "
                            + ", ".join((el.get("name") or "?")[:40] for el in hidden[:5]))

    # --- Hinweise auf Inhalt, der bleibt --------------------------------------------------------------------

    def _hints(self) -> None:
        if self.app != "ppt":
            return
        if any("/notesslides/" in n.lower() and n.endswith(".xml") and _has_text(d) for n, d in self.out.items()):
            self.notes.hint("Die Präsentation hat Sprechernotizen. Sie gehören zum Inhalt und bleiben.")
        if any(re.search(rb"<(?:\w+:)?sld\b[^>]*\sshow=\"(?:0|false)\"", d[:6000]) for n, d in self.out.items()
               if "/slides/" in n.lower() and n.endswith(".xml")):
            self.notes.hint("Die Präsentation hat ausgeblendete Folien. Ihr Inhalt bleibt.")


def _has_text(data: bytes) -> bool:
    """Notizseite mit eigenem Text (die Foliennummer steht in einem Feld ``a:fld`` und zählt nicht)."""
    root = parse(data, "Notizen")
    return any(local(el) == "t" and (el.text or "").strip() and local(el.getparent()) != "fld" for el in root.iter())


def _verify(dst: Path) -> None:
    """Jedes Ziel einer Beziehung muss es geben und einen Inhaltstyp haben, sonst meldet Office „beschädigt“."""
    parts = ziputil.read(dst)
    lower = {n.lower() for n in parts}
    types = {(el.get("PartName") or "").lstrip("/").lower() or "." + (el.get("Extension") or "").lower()
             for el in parse(parts[_CT], _CT)}
    for name, data in parts.items():
        if name != _CT and name.lower() not in types and "." + name.rpartition(".")[2].lower() not in types:
            raise CleanError(f"Kopie unvollständig (Typ von {name} fehlt) – abgebrochen.")
        if not name.lower().endswith(".rels"):
            continue
        base = "/" + name.replace("_rels/", "").removesuffix(".rels")
        for rel in parse(data, name):
            if (rel.get("TargetMode") or "").lower() == "external":
                continue
            target = unquote((rel.get("Target") or "").partition("#")[0]).replace("\\", "/")
            path = target if target.startswith("/") else posixpath.join(posixpath.dirname(base), target)
            if posixpath.normpath(path).lstrip("/").lower() not in lower:
                raise CleanError(f"Kopie unvollständig ({target} fehlt) – abgebrochen.")
