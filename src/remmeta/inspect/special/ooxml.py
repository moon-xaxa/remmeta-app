"""Office Open XML (docx/xlsx/pptx und Varianten): Kommentare, Änderungsverfolgung (mit gelöschtem Text),
versteckter Text, rsids, Vorlagen- und andere Pfade, externe Verknüpfungen, versteckte Blätter/Folien/Zeilen,
Sprechernotizen, Druckernamen, Personenlisten, Makros (nur anzeigen), Signaturen.

Die Dokumenteigenschaften (core.xml, app.xml, custom.xml) zeigt ExifTool; hier steht, was ExifTool nicht zeigt.
"""

from __future__ import annotations

import base64
import binascii
import io
import re
import zipfile
from collections import Counter
from urllib.parse import unquote, urlsplit

import olefile

from .. import fmt
from ..base import Context, FileInput, ZIP_ERRORS
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from ..sensitive import CAT_DEVICE, CAT_HIDDEN, CAT_LINK_ID, CAT_PERSON, CAT_SOFTWARE, CAT_TEXT, CAT_TIME
from . import vba
from .docutil import (EMAIL_RE, MAX_XML, add_path, attr, cert_names, find_paths, is_local_target, local, norm_path,
                      parse_xml, text_of)

G_DOC = "Office-Dokument"
G_COMM = "Office-Kommentare"
G_REV = "Office-Änderungen"
G_LINK = "Office-Verknüpfungen"
G_MACRO = "Makros"
KINDS = {"docx", "docm", "xlsx", "xlsm", "pptx", "pptm", "vsdx", "ooxml"}
MAX_ITEMS = 200  # Kommentare, Notizen usw. je Art
MAX_SHOW_TEXT = 2000

_REL_TYPES = {"attachedTemplate": "Vorlage", "hyperlink": "Link", "image": "Bild", "oleObject": "OLE-Objekt",
              "externalLinkPath": "Verknüpfte Arbeitsmappe", "externalLink": "Verknüpfte Arbeitsmappe",
              "frame": "Rahmen", "subDocument": "Filialdokument", "mailMergeSource": "Seriendruck-Quelle",
              "mailMergeHeaderSource": "Seriendruck-Quelle", "video": "Video", "audio": "Audio", "package": "Paket",
              "control": "Steuerelement", "slide": "Folie"}
_DATE_FIELDS = re.compile(r"^\d{4}-\d{2}-\d{2}")


def _date(v: str | None) -> str:
    return fmt.date(v) if v and _DATE_FIELDS.match(v) else (v or "")


class _Pkg:
    def __init__(self, path):
        self.zf = zipfile.ZipFile(path)
        self.names = [zi.filename for zi in self.zf.infolist() if not zi.is_dir()]
        self.sizes = {zi.filename: zi.file_size for zi in self.zf.infolist()}

    def read(self, name: str, limit: int = MAX_XML) -> bytes:
        if name not in self.sizes or self.sizes[name] > limit:
            return b""
        try:
            with self.zf.open(name) as fh:
                return fh.read(limit + 1)[:limit]
        except ZIP_ERRORS:
            return b""

    def xml(self, name: str):
        return parse_xml(self.read(name))

    def match(self, pattern: str) -> list[str]:
        rx = re.compile(pattern, re.I)
        return sorted((n for n in self.names if rx.fullmatch(n)), key=_natural)


def _natural(s: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


class OoxmlDetails:
    name = "Office-Details (OOXML)"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind in KINDS

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        try:
            pkg = _Pkg(f.path)
        except ZIP_ERRORS as e:
            r.add(G_DOC, "Hinweis", f"Office-Paket nicht lesbar: {e}")
            return r
        with pkg.zf:
            self.people: list[str] = []
            self.paths_seen: set[str] = set()
            if any(n.startswith("word/") for n in pkg.names):
                self._word(pkg, r)
            if any(n.startswith("xl/") for n in pkg.names):
                self._excel(pkg, r)
            if any(n.startswith("ppt/") for n in pkg.names):
                self._powerpoint(pkg, r)
            self._relationships(pkg, r)
            self._custom_xml(pkg, r)
            self._printers(pkg, r)
            self._paths_in_parts(pkg, r)
            self._macros(pkg, r)
            self._signatures(pkg, r)
            self._other_parts(pkg, r)
        if self.people:
            r.warnings.append(f"Office: Namen von Kommentar- oder Änderungs-Autoren ({len(self.people)} Person(en))")
        return r

    def _person(self, r: AnalyzerResult, group: str, label: str, name: str, note: str = "",
                once: bool = False) -> None:
        if not name or (once and name in self.people):
            return
        r.add(group, label, name, risk=RISK_WARN, cat=CAT_PERSON, note=note)
        if name not in self.people:
            self.people.append(name)

    # --- Word -----------------------------------------------------------------------------------------------------

    def _word(self, pkg: _Pkg, r: AnalyzerResult) -> None:
        parts = pkg.match(r"word/(document|header\d*|footer\d*|footnotes|endnotes|comments)\.xml")
        changes: Counter = Counter()
        authors: dict[str, list[str]] = {}
        deleted: list[str] = []
        hidden: list[str] = []
        for part in parts:
            root = pkg.xml(part)
            if root is None:
                continue
            for el in root.iter():
                name = local(el.tag)
                if name in ("ins", "del", "moveFrom", "moveTo", "rPrChange", "pPrChange", "sectPrChange",
                            "tblPrChange", "trPrChange", "tcPrChange", "cellIns", "cellDel"):
                    author = attr(el, "author") or "(ohne Namen)"
                    label = {"ins": "eingefügt", "del": "gelöscht", "moveFrom": "verschoben", "moveTo": "verschoben",
                             "cellIns": "eingefügt", "cellDel": "gelöscht"}.get(name, "Formatierung")
                    changes[label] += 1
                    authors.setdefault(author, []).append(attr(el, "date") or "")
                    if name in ("del", "moveFrom"):
                        t = "".join(x.text or "" for x in el.iter() if local(x.tag) in ("delText", "t"))
                        if t.strip():
                            deleted.append(t.strip())
                elif name == "vanish" and local(el.getparent().tag) == "rPr":
                    run = el.getparent().getparent()
                    if run is not None and local(run.tag) == "r":
                        t = "".join(x.text or "" for x in run.iter() if local(x.tag) == "t")
                        if t.strip():
                            hidden.append(t.strip())
        if changes:
            r.add(G_REV, "Änderungsverfolgung", ", ".join(f"{fmt.num(n)}× {k}" for k, n in changes.most_common()),
                  note="nicht angenommene Änderungen: Word zeigt sie je nach Ansicht gar nicht an")
            for author, dates in list(authors.items())[:50]:
                ds = sorted(d for d in dates if d)
                span = f", {_date(ds[0])}" + (f" bis {_date(ds[-1])}" if ds[-1] != ds[0] else "") if ds else ""
                self._person(r, G_REV, "Bearbeitet von", author)
                r.add(G_REV, f"{author}: Änderungen", f"{fmt.num(len(dates))}{span}", risk=RISK_INFO, cat=CAT_TIME)
            r.warnings.append("Office: nicht angenommene Änderungen (Änderungsverfolgung) vorhanden")
        if deleted:
            text = " ¦ ".join(deleted)
            r.add(G_REV, "Gelöschter Text (noch in der Datei)", text[:MAX_SHOW_TEXT] + (" …" if len(text) >
                                                                                         MAX_SHOW_TEXT else ""),
                  risk=RISK_WARN, cat=CAT_HIDDEN, note="als gelöscht markiert, aber nicht entfernt")
            r.warnings.append("Office: gelöschter Text steht noch in der Datei (Änderungsverfolgung)")
        if hidden:
            text = " ¦ ".join(hidden)
            r.add(G_DOC, "Versteckter Text", text[:MAX_SHOW_TEXT] + (" …" if len(text) > MAX_SHOW_TEXT else ""),
                  risk=RISK_WARN, cat=CAT_HIDDEN, note="als „ausgeblendet“ formatiert: unsichtbar, aber in der Datei")
            r.warnings.append("Office: versteckter (ausgeblendeter) Text vorhanden")
        self._word_comments(pkg, r)
        self._people_list(pkg, r, "word/people.xml")
        self._word_settings(pkg, r)
        styles = pkg.xml("word/styles.xml")
        if styles is not None:
            for el in styles.iter():
                if local(el.tag) == "lang" and local(el.getparent().tag) == "rPr":
                    if attr(el, "val"):
                        r.add(G_DOC, "Sprache (Standard)", attr(el, "val"), risk=RISK_INFO,
                              note="Spracheinstellung von Word beim Anlegen des Dokuments")
                    break

    def _word_comments(self, pkg: _Pkg, r: AnalyzerResult) -> None:
        root = pkg.xml("word/comments.xml")
        if root is None:
            return
        n = 0
        for c in root.iter():
            if local(c.tag) != "comment":
                continue
            n += 1
            if n > MAX_ITEMS:
                continue
            author, initials, date = attr(c, "author") or "", attr(c, "initials") or "", attr(c, "date")
            text = text_of(c)
            r.add(G_COMM, f"Kommentar {n}", text or "(ohne Text)", risk=RISK_WARN if text else "", cat=CAT_TEXT)
            self._person(r, G_COMM, f"Kommentar {n} – Autor", author, f"Kürzel {initials}" if initials else "")
            if date:
                r.add(G_COMM, f"Kommentar {n} – Zeit", _date(date), risk=RISK_INFO, cat=CAT_TIME)
        if n:
            r.add(G_COMM, "Anzahl Kommentare", fmt.num(n))

    def _people_list(self, pkg: _Pkg, r: AnalyzerResult, part: str) -> None:
        root = pkg.xml(part)
        if root is None:
            return
        for p in root.iter():
            if local(p.tag) != "person":
                continue
            name = attr(p, "author") or attr(p, "displayName") or ""
            info = next((x for x in p.iter() if local(x.tag) == "presenceInfo"), None)
            uid = attr(info, "userId") if info is not None else attr(p, "userId")
            provider = attr(info, "providerId") if info is not None else attr(p, "providerId")
            self._person(r, G_COMM, "Person (Personenliste)", name, once=True)
            if uid:
                r.add(G_COMM, f"{name or 'Person'}: Konto-Kennung", uid + (f" ({provider})" if provider else ""),
                      risk=RISK_WARN, cat=CAT_PERSON,
                      note="Benutzerkonto (z. B. E-Mail-Adresse oder Microsoft-/Active-Directory-Kennung)")

    def _word_settings(self, pkg: _Pkg, r: AnalyzerResult) -> None:
        root = pkg.xml("word/settings.xml")
        if root is None:
            return
        rsids = []
        for el in root.iter():
            name = local(el.tag)
            if name == "rsid":
                rsids.append(attr(el, "val"))
            elif name == "rsidRoot":
                r.add(G_DOC, "rsid-Wurzel", attr(el, "val") or "", risk=RISK_INFO, cat=CAT_LINK_ID,
                      note="Kennung der ersten Bearbeitungssitzung: gleich in allen Dokumenten, die aus diesem entstanden")
            elif name == "docVar":
                r.add(G_DOC, f"Dokumentvariable „{attr(el, 'name')}“", (attr(el, "val") or "")[:2000],
                      risk=RISK_WARN, cat=CAT_TEXT, note="unsichtbar gespeicherter Wert (oft von Vorlagen oder Add-ins)")
            elif name == "trackRevisions" and attr(el, "val") not in ("0", "false", "off"):
                r.add(G_REV, "Änderungen aufzeichnen", "eingeschaltet",
                      note="neue Änderungen werden mit Namen und Zeit gespeichert")
            elif name == "removePersonalInformation":
                r.add(G_DOC, "Persönliche Angaben beim Speichern entfernen", "eingeschaltet",
                      note="Word ersetzt Autorennamen durch „Autor“")
            elif name in ("documentProtection", "writeProtection") and (attr(el, "enforcement") in ("1", "true", "on")
                                                                         or name == "writeProtection"):
                r.add(G_DOC, "Schreibschutz", attr(el, "edit") or "ja")
            elif name in ("connectString", "query") and attr(el, "val"):
                v = attr(el, "val") or ""
                r.add(G_LINK, "Seriendruck: " + ("Verbindung" if name == "connectString" else "Abfrage"), v[:2000],
                      risk=RISK_WARN, cat=CAT_TEXT, note="kann Pfade und Benutzernamen der Datenquelle enthalten")
        if rsids:
            r.add(G_DOC, "Bearbeitungssitzungen (rsid)", fmt.num(len(rsids)),
                  note="Word vergibt pro Sitzung eine Kennung; die Zahl zeigt, wie oft das Dokument bearbeitet wurde")

    # --- Excel ----------------------------------------------------------------------------------------------------

    def _excel(self, pkg: _Pkg, r: AnalyzerResult) -> None:
        wb = pkg.xml("xl/workbook.xml")
        if wb is not None:
            hidden_sheets = []
            for el in wb.iter():
                name = local(el.tag)
                if name == "absPath" and attr(el, "url"):
                    self._path(r, G_LINK, "Speicherort (absPath)", attr(el, "url"),
                               "Ordner, in dem die Arbeitsmappe zuletzt gespeichert wurde")
                elif name == "fileVersion":
                    v = ", ".join(f"{k}={attr(el, k)}" for k in ("appName", "lastEdited", "lowestEdited", "rupBuild")
                                  if attr(el, k))
                    if v:
                        r.add(G_DOC, "Excel-Version", v, risk=RISK_INFO, cat=CAT_SOFTWARE)
                elif name == "sheet" and attr(el, "state") in ("hidden", "veryHidden"):
                    very = attr(el, "state") == "veryHidden"
                    hidden_sheets.append(f"{attr(el, 'name')}" + (" (nur per Makro sichtbar)" if very else ""))
                elif name == "definedName" and attr(el, "hidden") in ("1", "true"):
                    r.add(G_DOC, "Versteckter Name", f"{attr(el, 'name')} = {(el.text or '')[:200]}")
                elif name == "fileSharing" and attr(el, "userName"):
                    self._person(r, G_DOC, "Schreibschutz gesetzt von", attr(el, "userName"))
            if hidden_sheets:
                r.add(G_DOC, "Ausgeblendete Blätter", ", ".join(hidden_sheets)[:2000], risk=RISK_WARN, cat=CAT_HIDDEN)
                r.warnings.append(f"Excel: {len(hidden_sheets)} ausgeblendete(s) Blatt/Blätter")
        rows = cols = 0
        for part in pkg.match(r"xl/worksheets/sheet\d+\.xml"):
            raw = pkg.read(part)
            rows += len(re.findall(rb"<(?:\w+:)?row\b[^>]*\bhidden=\"(?:1|true)\"", raw))
            cols += len(re.findall(rb"<(?:\w+:)?col\b[^>]*\bhidden=\"(?:1|true)\"", raw))
        if rows or cols:
            r.add(G_DOC, "Ausgeblendete Zeilen/Spalten", f"{fmt.num(rows)} Zeile(n), {fmt.num(cols)} Spaltenbereich(e)",
                  risk=RISK_WARN, cat=CAT_HIDDEN, note="Inhalt ist da, wird aber nicht angezeigt")
        n = 0
        for part in pkg.match(r"xl/comments\d*\.xml"):
            root = pkg.xml(part)
            if root is None:
                continue
            authors = [a.text or "" for a in root.iter() if local(a.tag) == "author"]
            for a in authors:
                self._person(r, G_COMM, "Notiz-Autor", a)
            for c in root.iter():
                if local(c.tag) == "comment":
                    n += 1
                    if n <= MAX_ITEMS:
                        r.add(G_COMM, f"Notiz {attr(c, 'ref') or n}", text_of(c), risk=RISK_WARN, cat=CAT_TEXT)
        persons = {}
        for part in pkg.match(r"xl/persons/person\d*\.xml"):
            root = pkg.xml(part)
            for p in (root.iter() if root is not None else []):
                if local(p.tag) == "person":
                    persons[attr(p, "id")] = attr(p, "displayName") or ""
                    self._person(r, G_COMM, "Person (Personenliste)", attr(p, "displayName") or "", once=True)
                    if attr(p, "userId"):
                        r.add(G_COMM, f"{attr(p, 'displayName')}: Konto-Kennung",
                              f"{attr(p, 'userId')} ({attr(p, 'providerId') or '?'})", risk=RISK_WARN, cat=CAT_PERSON)
        for part in pkg.match(r"xl/threadedComments/threadedComment\d*\.xml"):
            root = pkg.xml(part)
            for c in (root.iter() if root is not None else []):
                if local(c.tag) == "threadedComment":
                    n += 1
                    if n <= MAX_ITEMS:
                        who = persons.get(attr(c, "personId"), "")
                        r.add(G_COMM, f"Kommentar {attr(c, 'ref') or n}", text_of(c) +
                              (f" – {who}" if who else "") + (f", {_date(attr(c, 'dT'))}" if attr(c, "dT") else ""),
                              risk=RISK_WARN, cat=CAT_TEXT)
        for part in pkg.match(r"xl/pivotCache/pivotCacheDefinition\d*\.xml"):
            root = pkg.xml(part)
            if root is not None and attr(root, "refreshedBy"):
                self._person(r, G_DOC, "Pivot-Tabelle aktualisiert von", attr(root, "refreshedBy"))
                if attr(root, "refreshedDate"):
                    r.add(G_DOC, "Pivot-Tabelle aktualisiert (Excel-Datum)", attr(root, "refreshedDate"),
                          risk=RISK_INFO, cat=CAT_TIME)
        conn = pkg.read("xl/connections.xml").decode("utf-8", "replace")
        for m in re.finditer(r'\bconnection="([^"]+)"', conn):
            r.add(G_LINK, "Datenverbindung", m.group(1)[:2000], risk=RISK_WARN, cat=CAT_TEXT,
                  note="Verbindung zu einer Datenbank oder Datei, oft mit Pfad und Benutzername")

    # --- PowerPoint -----------------------------------------------------------------------------------------------

    def _powerpoint(self, pkg: _Pkg, r: AnalyzerResult) -> None:
        hidden = []
        for part in pkg.match(r"ppt/slides/slide\d+\.xml"):
            head = pkg.read(part, 4096)
            if re.search(rb"<p:sld\b[^>]*\bshow=\"(?:0|false)\"", head):
                hidden.append(re.search(r"(\d+)\.xml$", part).group(1))
        if hidden:
            r.add(G_DOC, "Ausgeblendete Folien", "Folie " + ", ".join(hidden), risk=RISK_WARN, cat=CAT_HIDDEN,
                  note="werden bei der Präsentation übersprungen, stehen aber in der Datei (Nummer der Folien-Datei)")
            r.warnings.append(f"PowerPoint: {len(hidden)} ausgeblendete Folie(n)")
        notes = 0
        for part in pkg.match(r"ppt/notesSlides/notesSlide\d+\.xml"):
            root = pkg.xml(part)
            if root is None:
                continue
            text = " ".join(t.text or "" for t in root.iter() if local(t.tag) == "t").strip()
            text = re.sub(r"^\d+\s*$", "", text)  # nur die Foliennummer
            if text:
                notes += 1
                if notes <= MAX_ITEMS:
                    num = re.search(r"(\d+)\.xml$", part).group(1)
                    r.add(G_COMM, f"Sprechernotiz {num}", text[:MAX_SHOW_TEXT], risk=RISK_WARN, cat=CAT_TEXT,
                          note="nur in der Referentenansicht sichtbar")
        if notes:
            r.warnings.append(f"PowerPoint: {notes} Sprechernotiz(en)")
        authors = {}
        root = pkg.xml("ppt/commentAuthors.xml")
        for a in (root.iter() if root is not None else []):
            if local(a.tag) == "cmAuthor":
                authors[attr(a, "id")] = attr(a, "name") or ""
                self._person(r, G_COMM, "Kommentar-Autor", attr(a, "name") or "",
                             f"Kürzel {attr(a, 'initials')}" if attr(a, "initials") else "")
        root = pkg.xml("ppt/authors.xml")
        for a in (root.iter() if root is not None else []):
            if local(a.tag) == "author":
                authors[attr(a, "id")] = attr(a, "name") or ""
                self._person(r, G_COMM, "Kommentar-Autor", attr(a, "name") or "")
                if attr(a, "userId"):
                    r.add(G_COMM, f"{attr(a, 'name')}: Konto-Kennung",
                          f"{attr(a, 'userId')} ({attr(a, 'providerId') or '?'})", risk=RISK_WARN, cat=CAT_PERSON)
        n = 0
        for part in pkg.match(r"ppt/comments/(comment|modernComment_)[\w]*\.xml"):
            root = pkg.xml(part)
            for c in (root.iter() if root is not None else []):
                if local(c.tag) == "cm":
                    n += 1
                    if n <= MAX_ITEMS:
                        who = authors.get(attr(c, "authorId"), "")
                        when = attr(c, "dt") or attr(c, "created")
                        r.add(G_COMM, f"Folienkommentar {n}", text_of(c) + (f" – {who}" if who else "") +
                              (f", {_date(when)}" if when else ""), risk=RISK_WARN, cat=CAT_TEXT)

    # --- Gemeinsam -------------------------------------------------------------------------------------------------

    def _path(self, r: AnalyzerResult, group: str, label: str, path: str, note: str = "") -> None:
        key = norm_path(path)
        if key in self.paths_seen:
            return
        self.paths_seen.add(key)
        add_path(r, group, label, path, note)

    def _relationships(self, pkg: _Pkg, r: AnalyzerResult) -> None:
        web: Counter = Counter()
        loads = []
        for part in pkg.match(r".*\.rels"):
            root = pkg.xml(part)
            if root is None:
                continue
            for rel in root:
                if local(rel.tag) != "Relationship" or (rel.get("TargetMode") or "") != "External":
                    continue
                target = rel.get("Target") or ""
                kind = (rel.get("Type") or "").rsplit("/", 1)[-1]
                label = _REL_TYPES.get(kind, kind)
                if is_local_target(target):
                    self._path(r, G_LINK, f"{label} (Pfad)", unquote(target),
                               "Verweis auf eine Datei auf einem Rechner oder Server")
                elif target.lower().startswith(("http:", "https:")):
                    if kind in ("image", "frame", "oleObject", "attachedTemplate", "video", "audio"):
                        loads.append(f"{label}: {target}")
                    else:
                        web[urlsplit(target).hostname or "?"] += 1
                elif target.lower().startswith("mailto:"):
                    self._person(r, G_LINK, "E-Mail-Link", target[7:].split("?")[0])
                elif kind == "attachedTemplate" or kind.startswith("mailMerge"):
                    self._path(r, G_LINK, label, unquote(target))
        for item in loads[:30]:
            r.add(G_LINK, "Lädt beim Öffnen aus dem Internet", item, risk=RISK_WARN,
                  note="der Server sieht, wann und von wo das Dokument geöffnet wird")
        if loads:
            r.warnings.append(f"Office-Dokument lädt beim Öffnen {len(loads)} Inhalt(e) aus dem Internet")
        if web:
            r.add(G_LINK, "Links ins Internet", f"{fmt.num(sum(web.values()))} zu " +
                  ", ".join(h for h, _ in web.most_common(15)) + (" …" if len(web) > 15 else ""))

    def _custom_xml(self, pkg: _Pkg, r: AnalyzerResult) -> None:
        for part in pkg.match(r"customXml/item\d+\.xml")[:30]:
            root = pkg.xml(part)
            if root is None:
                continue
            shown = 0
            for el in root.iter():
                if len(el) or not (el.text or "").strip() or shown >= 40:
                    continue
                v = el.text.strip()
                shown += 1
                personal = bool(EMAIL_RE.search(v)) or local(el.tag).lower() in ("author", "editor", "creator", "owner")
                r.add(G_DOC, f"Zusatzdaten ({part.split('/')[-1]}): {local(el.tag)}", v[:1000],
                      risk=RISK_WARN if personal else RISK_INFO, cat=CAT_PERSON if personal else "",
                      note="eigene XML-Daten, z. B. Eigenschaften aus SharePoint oder einem Dokumentensystem")

    def _printers(self, pkg: _Pkg, r: AnalyzerResult) -> None:
        names = []
        for part in pkg.match(r".*/printerSettings/printerSettings\d*\.bin")[:20]:
            raw = pkg.read(part, 1 << 20)
            name = raw[:64].decode("utf-16-le", "replace").split("\x00")[0].strip()
            if name and name.isprintable() and name not in names:
                names.append(name)
        for n in names:
            r.add(G_DOC, "Drucker", n, risk=RISK_WARN, cat=CAT_DEVICE,
                  note="Druckereinstellungen aus dem Programm: Name des zuletzt gewählten Druckers")

    def _paths_in_parts(self, pkg: _Pkg, r: AnalyzerResult) -> None:
        count = 0
        for part in pkg.names:
            if not part.lower().endswith(".xml") or count >= 50:  # .rels: schon bei den Verknüpfungen
                continue
            text = pkg.read(part).decode("utf-8", "replace")
            for p in find_paths(text.replace("&quot;", '"').replace("\\\\", "\\"), 20):
                if norm_path(p) not in self.paths_seen:
                    count += 1
                    self._path(r, G_LINK, f"Pfad in {part}", p)

    def _macros(self, pkg: _Pkg, r: AnalyzerResult) -> None:
        bins = [n for n in pkg.names if n.lower().endswith("vbaproject.bin")]
        for name in bins:
            data = pkg.read(name, 64 << 20)
            try:
                ole = olefile.OleFileIO(io.BytesIO(data))
            except (OSError, ValueError) as e:
                r.add(G_MACRO, "VBA-Projekt", f"{name}: nicht lesbar ({e})")
                continue
            with ole:
                for storage in vba.vba_storages(ole):
                    report_vba(r, vba.read_project(ole, storage), full=False)
            r.add(G_MACRO, "Quelltext", f"steht bei der eingebetteten Datei „{name}“")
        if bins:
            r.warnings.append("Office-Dokument enthält Makros (VBA)")
        for name in pkg.match(r".*/activeX/activeX\d+\.(xml|bin)")[:1]:
            r.add(G_MACRO, "ActiveX-Steuerelemente", "vorhanden", risk=RISK_INFO)

    def _signatures(self, pkg: _Pkg, r: AnalyzerResult) -> None:
        for part in pkg.match(r"_xmlsignatures/sig\d+\.xml"):
            text = pkg.read(part).decode("utf-8", "replace")
            for m in re.finditer(r"<(?:\w+:)?X509Certificate>([^<]+)<", text):
                try:
                    der = base64.b64decode(re.sub(r"\s+", "", m.group(1)))
                except (binascii.Error, ValueError):
                    continue
                names = cert_names(der, 24)
                if names:
                    r.add(G_DOC, "Digitale Signatur: Zertifikat", "; ".join(names), risk=RISK_WARN, cat=CAT_PERSON)
            for m in re.finditer(r"<(?:\w+:)?SignatureComments>([^<]+)<", text):
                r.add(G_DOC, "Digitale Signatur: Kommentar", m.group(1), risk=RISK_WARN, cat=CAT_TEXT)
            for m in re.finditer(r"<(?:\w+:)?SigningTime>([^<]+)<", text):
                r.add(G_DOC, "Digitale Signatur: Zeit", _date(m.group(1)), risk=RISK_INFO, cat=CAT_TIME)

    def _other_parts(self, pkg: _Pkg, r: AnalyzerResult) -> None:
        thumbs = [n for n in pkg.names if re.match(r"docProps/thumbnail\.\w+$", n, re.I)]
        if thumbs:
            r.add(G_DOC, "Vorschaubild", thumbs[0], risk=RISK_INFO,
                  note="Bild der ersten Seite beim letzten Speichern (wird mit untersucht)")
        emb = [n for n in pkg.names if re.search(r"/embeddings/", n)]
        if emb:
            r.add(G_DOC, "Eingebettete Objekte", f"{fmt.num(len(emb))}: " + ", ".join(n.split("/")[-1] for n in emb[:20]),
                  note="eingefügte Dateien (werden mit untersucht; OLE-Pakete enthalten oft den Original-Pfad)")
        fonts = [n for n in pkg.names if re.match(r"word/fonts/", n)]
        if fonts:
            r.add(G_DOC, "Eingebettete Schriften", fmt.num(len(fonts)))


def report_vba(r: AnalyzerResult, proj: vba.VbaProject, *, full: bool) -> None:
    """Makro-Projekt anzeigen; ``full`` mit Quelltext (bei der OLE-Datei selbst), sonst nur Überblick."""
    r.add(G_MACRO, "VBA-Projekt", (proj.name or "(ohne Namen)") + f" ({proj.storage})")
    if proj.description:
        r.add(G_MACRO, "Beschreibung", proj.description, risk=RISK_WARN, cat=CAT_TEXT)
    if proj.helpfile:
        add_path(r, G_MACRO, "Hilfedatei", proj.helpfile)
    for ref in proj.references[:30]:
        if is_local_target(ref) or re.match(r"[A-Za-z]:\\", ref):
            add_path(r, G_MACRO, "Verweis (Bibliothek)", ref, "Pfad einer verwendeten Bibliothek auf dem Rechner")
    r.add(G_MACRO, "Module", ", ".join(f"{m.name} ({m.kind}, {fmt.num(len(m.code.splitlines()))} Zeilen)"
                                       for m in proj.modules) or "keine lesbar")
    auto = proj.auto_exec()
    if auto:
        r.add(G_MACRO, "Startet automatisch", ", ".join(auto), risk=RISK_WARN,
              note="läuft beim Öffnen oder Schließen, wenn Makros erlaubt werden")
    sus = proj.suspicious()
    if sus:
        r.add(G_MACRO, "Auffällige Befehle", ", ".join(sus), risk=RISK_WARN,
              note="können Programme starten, Dateien laden oder auf das System zugreifen")
    for e in proj.errors[:5]:
        r.add(G_MACRO, "Hinweis", e)
    if full:
        for m in proj.modules[:50]:
            code = vba.strip_attributes(m.code)
            if code:
                r.add(G_MACRO, f"Quelltext {m.name}", code[:8000] + (" …" if len(code) > 8000 else ""),
                      note="nur angezeigt, nie ausgeführt")
