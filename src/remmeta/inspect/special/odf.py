"""OpenDocument (odt/ods/odp/odg): Änderungsverfolgung (mit gelöschtem Text), Anmerkungen mit Autor, versteckte
Bereiche/Blätter/Folien/Zeilen, Sprechernotizen, Vorlagenpfad, Druckername, gespeicherte Versionen (komplette
frühere Fassungen in der Datei), Makros (Basic, nur anzeigen), Pfade und Verweise.

meta.xml (Urheber, Bearbeitungszeit, Programm …) zeigt ExifTool; hier steht, was ExifTool nicht zeigt.
"""

from __future__ import annotations

import base64
import binascii
import re
from collections import Counter
from urllib.parse import unquote, urlsplit

from .. import fmt
from ..base import Context, FileInput, ZIP_ERRORS
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from ..sensitive import CAT_DEVICE, CAT_HIDDEN, CAT_LINK_ID, CAT_PERSON, CAT_TEXT, CAT_TIME
from .docutil import add_path, attr, find_paths, is_local_target, local, norm_path, text_of
from .ooxml import G_COMM, G_DOC, G_LINK, G_MACRO, G_REV, MAX_ITEMS, MAX_SHOW_TEXT, _date, _Pkg

G_VERS = "Office-Fassungen"
KINDS = {"odt", "ods", "odp", "odg", "odf"}


class OdfDetails:
    name = "OpenDocument-Details"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind in KINDS

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        try:
            pkg = _Pkg(f.path)
        except ZIP_ERRORS as e:
            r.add(G_DOC, "Hinweis", f"OpenDocument nicht lesbar: {e}")
            return r
        self.people: list[str] = []
        self.paths: set[str] = set()
        with pkg.zf:
            manifest = pkg.read("META-INF/manifest.xml")
            if b"encryption-data" in manifest:
                r.add(G_DOC, "Verschlüsselt", "mit Passwort geschützt (Inhalt nicht lesbar)")
                r.warnings.append("Verschlüsseltes OpenDocument: Inhalt nicht untersucht")
            styles = pkg.xml("styles.xml")
            content = pkg.xml("content.xml")
            hidden_styles = _hidden_styles([x for x in (styles, content) if x is not None])
            for part, root in (("content.xml", content), ("styles.xml", styles)):
                if root is not None:
                    self._content(part, root, hidden_styles, r)
            self._meta(pkg, r)
            self._settings(pkg, r)
            self._versions(pkg, r)
            self._macros(pkg, r)
            if b"encryption-data" not in manifest:  # sonst ist alles „nicht lesbar“, und das steht schon oben
                pkg.zf.report(r, G_DOC)
            if any(n.startswith("Thumbnails/") for n in pkg.names):
                r.add(G_DOC, "Vorschaubild", "Thumbnails/thumbnail.png", risk=RISK_INFO,
                      note="Bild der ersten Seite beim letzten Speichern (wird mit untersucht)")
        if self.people:
            r.warnings.append(f"OpenDocument: Namen von Anmerkungs- oder Änderungs-Autoren ({len(self.people)})")
        return r

    def _person(self, r: AnalyzerResult, group: str, label: str, name: str) -> None:
        if name:
            r.add(group, label, name, risk=RISK_WARN, cat=CAT_PERSON)
            if name not in self.people:
                self.people.append(name)

    def _path(self, r: AnalyzerResult, group: str, label: str, path: str, note: str = "") -> None:
        key = norm_path(path)
        if key not in self.paths:
            self.paths.add(key)
            add_path(r, group, label, unquote(path), note)

    def _content(self, part: str, root, hidden_styles: dict[str, set[str]], r: AnalyzerResult) -> None:
        changes: Counter = Counter()
        authors: dict[str, list[str]] = {}
        deleted: list[str] = []
        hidden: list[str] = []
        hidden_sheets: list[str] = []
        hidden_slides: list[str] = []
        hidden_rows = 0
        notes = annots = 0
        web: Counter = Counter()
        for el in root.iter():
            name = local(el.tag)
            if name == "changed-region":
                kind = next((local(c.tag) for c in el if local(c.tag) in ("insertion", "deletion", "format-change")),
                            "")
                label = {"insertion": "eingefügt", "deletion": "gelöscht"}.get(kind, "Formatierung")
                changes[label] += 1
                info = next((c for c in el.iter() if local(c.tag) == "change-info"), None)
                if info is not None:
                    who = next((c.text or "" for c in info if local(c.tag) == "creator"), "") or "(ohne Namen)"
                    when = next((c.text or "" for c in info if local(c.tag) == "date"), "")
                    authors.setdefault(who, []).append(when)
                if kind == "deletion":
                    t = " ".join(text_of(p) for p in el.iter() if local(p.tag) in ("p", "h"))
                    if t.strip():
                        deleted.append(t.strip())
            elif name == "annotation":
                annots += 1
                if annots <= MAX_ITEMS:
                    who = next((c.text or "" for c in el if local(c.tag) == "creator"), "")
                    when = next((c.text or "" for c in el if local(c.tag) == "date"), "")
                    initials = next((c.text or "" for c in el if local(c.tag) == "creator-initials"), "")
                    text = " ".join(text_of(p) for p in el if local(p.tag) in ("p", "list"))
                    r.add(G_COMM, f"Anmerkung {annots}", text or "(ohne Text)", risk=RISK_WARN if text else "",
                          cat=CAT_TEXT)
                    self._person(r, G_COMM, f"Anmerkung {annots} – Autor", who + (f" ({initials})" if initials else ""))
                    if when:
                        r.add(G_COMM, f"Anmerkung {annots} – Zeit", _date(when), risk=RISK_INFO, cat=CAT_TIME)
            elif name == "section" and attr(el, "display") == "none":
                hidden.append(f"Bereich „{attr(el, 'name') or '?'}“: {text_of(el, 500)}")
            elif name in ("hidden-paragraph", "hidden-text") and attr(el, "is-hidden") in ("true", None):
                hidden.append(text_of(el, 500) or f"({name})")
            elif name == "table" and attr(el, "style-name") in hidden_styles.get("table", set()):
                hidden_sheets.append(attr(el, "name") or "?")
            elif name == "page" and attr(el, "style-name") in hidden_styles.get("drawing-page", set()):
                hidden_slides.append(attr(el, "name") or "?")
            elif name in ("table-row", "table-column") and attr(el, "visibility") in ("collapse", "filter"):
                hidden_rows += int(attr(el, "number-rows-repeated") or attr(el, "number-columns-repeated") or 1)
            elif name == "notes" and part == "content.xml":
                t = text_of(el)
                if t:
                    notes += 1
                    if notes <= MAX_ITEMS:
                        r.add(G_COMM, f"Sprechernotiz {notes}", t[:MAX_SHOW_TEXT], risk=RISK_WARN, cat=CAT_TEXT,
                              note="nur in der Referentenansicht sichtbar")
            href = attr(el, "href")
            if href:
                if is_local_target(href) or re.match(r"[A-Za-z]:[\\/]", href):
                    self._path(r, G_LINK, "Verweis auf Datei (Pfad)", href,
                               "verknüpftes Bild, Objekt oder Link auf eine Datei auf dem Rechner")
                elif href.lower().startswith(("http:", "https:")):
                    web[urlsplit(href).hostname or "?"] += 1
                    if name in ("image", "object", "plugin"):
                        r.add(G_LINK, "Lädt beim Öffnen aus dem Internet", href, risk=RISK_WARN,
                              note="der Server sieht, wann und von wo das Dokument geöffnet wird")
        if changes:
            r.add(G_REV, "Änderungsverfolgung", ", ".join(f"{fmt.num(n)}× {k}" for k, n in changes.most_common()))
            for who, dates in list(authors.items())[:50]:
                ds = sorted(d for d in dates if d)
                self._person(r, G_REV, "Bearbeitet von", who)
                r.add(G_REV, f"{who}: Änderungen", fmt.num(len(dates)) + (f", {_date(ds[0])} bis {_date(ds[-1])}"
                                                                          if ds else ""), risk=RISK_INFO, cat=CAT_TIME)
            r.warnings.append("OpenDocument: aufgezeichnete Änderungen vorhanden")
        if deleted:
            text = " ¦ ".join(deleted)
            r.add(G_REV, "Gelöschter Text (noch in der Datei)", text[:MAX_SHOW_TEXT], risk=RISK_WARN, cat=CAT_HIDDEN,
                  note="als gelöscht aufgezeichnet, aber nicht entfernt")
            r.warnings.append("OpenDocument: gelöschter Text steht noch in der Datei (Änderungen aufzeichnen)")
        if hidden:
            r.add(G_DOC, "Versteckter Inhalt", " ¦ ".join(hidden)[:MAX_SHOW_TEXT], risk=RISK_WARN, cat=CAT_HIDDEN,
                  note="ausgeblendet: unsichtbar, aber in der Datei")
            r.warnings.append("OpenDocument: ausgeblendeter Inhalt vorhanden")
        if hidden_sheets:
            r.add(G_DOC, "Ausgeblendete Tabellen", ", ".join(hidden_sheets), risk=RISK_WARN, cat=CAT_HIDDEN)
            r.warnings.append(f"OpenDocument: {len(hidden_sheets)} ausgeblendete Tabelle(n)")
        if hidden_slides:
            r.add(G_DOC, "Ausgeblendete Folien", ", ".join(hidden_slides), risk=RISK_WARN, cat=CAT_HIDDEN)
        if hidden_rows:
            r.add(G_DOC, "Ausgeblendete Zeilen/Spalten", fmt.num(hidden_rows), risk=RISK_WARN, cat=CAT_HIDDEN)
        if web:
            r.add(G_LINK, "Links ins Internet", f"{fmt.num(sum(web.values()))} zu " +
                  ", ".join(h for h, _ in web.most_common(15)))
        for p in find_paths(" ".join(t for t in root.itertext() if t and ("\\" in t or "/" in t))[:2_000_000], 20):
            self._path(r, G_LINK, f"Pfad in {part}", p)

    def _meta(self, pkg: _Pkg, r: AnalyzerResult) -> None:
        root = pkg.xml("meta.xml")
        if root is None:
            return
        for el in root.iter():
            name = local(el.tag)
            if name == "template" and attr(el, "href"):
                href = attr(el, "href") or ""
                if is_local_target(href) or "/" in href or "\\" in href:
                    self._path(r, G_LINK, "Vorlage", href, "Vorlage, aus der das Dokument entstand")
                else:
                    r.add(G_DOC, "Vorlage", href, risk=RISK_INFO)
            elif name == "auto-reload" and attr(el, "href"):
                self._path(r, G_LINK, "Automatisch neu laden von", attr(el, "href") or "")
            elif name == "printed-by" and el.text:
                self._person(r, G_DOC, "Zuletzt gedruckt von", el.text.strip())

    def _settings(self, pkg: _Pkg, r: AnalyzerResult) -> None:
        root = pkg.xml("settings.xml")
        if root is None:
            return
        for el in root.iter():
            if local(el.tag) != "config-item":
                continue
            key, val = attr(el, "name") or "", (el.text or "").strip()
            if not val:
                continue
            if key == "PrinterName":
                r.add(G_DOC, "Drucker", val, risk=RISK_WARN, cat=CAT_DEVICE,
                      note="zuletzt gewählter Drucker (aus den Dokumenteinstellungen)")
            elif key == "PrinterSetup":
                try:
                    raw = base64.b64decode(val[:200_000])
                except (binascii.Error, ValueError):
                    r.unread(G_DOC, ["PrinterSetup"])
                    continue
                words = [w.decode("latin-1") for w in re.findall(rb"[\x20-\x7e]{4,}", raw[:4096])]
                if words:
                    r.add(G_DOC, "Druckereinrichtung", ", ".join(dict.fromkeys(words[:6])), risk=RISK_WARN,
                          cat=CAT_DEVICE, note="Drucker- und Treibername in den Druckeinstellungen")
            elif key in ("CurrentDatabaseDataSource", "CurrentDatabaseCommand"):
                r.add(G_LINK, "Datenquelle (" + ("Name" if key.endswith("Source") else "Befehl") + ")", val,
                      risk=RISK_WARN, cat=CAT_TEXT)
            elif key == "RsidRoot":
                r.add(G_DOC, "rsid-Wurzel", val, risk=RISK_INFO, cat=CAT_LINK_ID,
                      note="Kennung der ersten Bearbeitungssitzung: gleich in allen Dokumenten, die aus diesem entstanden")

    def _versions(self, pkg: _Pkg, r: AnalyzerResult) -> None:
        root = pkg.xml("VersionList.xml")
        if root is None:
            return
        n = 0
        for el in root.iter():
            if local(el.tag) != "version-entry":
                continue
            n += 1
            title, comment = attr(el, "title") or "", attr(el, "comment") or ""
            who, when = attr(el, "creator") or "", attr(el, "date-time") or ""
            r.add(G_VERS, f"Version {n}", f"„{title}“" + (f", {_date(when)}" if when else "") +
                  (f" – {comment}" if comment else ""), risk=RISK_WARN, cat=CAT_TEXT if comment else "",
                  note="vollständige frühere Fassung in der Datei (wird mit untersucht)")
            self._person(r, G_VERS, f"Version {n} – gespeichert von", who)
        if n:
            r.warnings.append(f"OpenDocument enthält {n} gespeicherte frühere Version(en)")

    def _macros(self, pkg: _Pkg, r: AnalyzerResult) -> None:
        mods = [n for n in pkg.names if re.match(r"(Basic|Scripts)/.+", n) and not n.endswith(("script-lb.xml",
                                                                                                 "script-lc.xml",
                                                                                                 "manifest.xml"))]
        if not mods:
            return
        for name in mods[:50]:
            raw = pkg.read(name, 4 << 20)
            text = raw.decode("utf-8", "replace")
            m = re.search(r"<script:module[^>]*>(.*)</script:module>", text, re.S)
            code = m.group(1) if m else text
            code = code.replace("&quot;", '"').replace("&apos;", "'").replace("&lt;", "<").replace("&gt;", ">") \
                .replace("&amp;", "&").strip()
            if code:
                r.add(G_MACRO, f"Makro {name}", code[:8000], note="nur angezeigt, nie ausgeführt")
        r.warnings.append("OpenDocument enthält Makros")


def _hidden_styles(roots) -> dict[str, set[str]]:
    """Automatische Formatvorlagen, die Tabellen oder Folien ausblenden."""
    out: dict[str, set[str]] = {}
    for root in roots:
        for st in root.iter():
            if local(st.tag) != "style":
                continue
            fam = attr(st, "family") or ""
            for props in st:
                if (local(props.tag) == "table-properties" and attr(props, "display") == "false") or \
                        (local(props.tag) == "drawing-page-properties" and attr(props, "visibility") == "hidden"):
                    out.setdefault(fam, set()).add(attr(st, "name") or "")
    return out
