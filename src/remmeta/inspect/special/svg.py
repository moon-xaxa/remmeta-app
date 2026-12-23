"""SVG: Editor-Spuren (Inkscape, Illustrator, draw.io …), Pfade mit Benutzernamen, Kommentare, Metadaten,
externe Verweise (laden beim Öffnen etwas aus dem Internet), Skripte, eingebettete Bilder (→ rekursiv).
"""

from __future__ import annotations

import base64
import binascii
import gzip
import html
import re
import urllib.parse
import xml.etree.ElementTree as ET

from ..base import Context, FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult, EmbeddedItem
from ..sensitive import CAT_PERSON, CAT_SOFTWARE, CAT_TEXT

_PERSON_DC = {"dc:creator", "dc:rights", "dc:publisher", "dc:contributor", "cc:Agent"}
GROUP = "SVG-Spuren"
MAX_SVG = 64 * 1024 * 1024
_NS = {
    "http://www.inkscape.org/namespaces/inkscape": "inkscape",
    "http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd": "sodipodi",
    "http://www.w3.org/1999/xlink": "xlink", "http://www.w3.org/2000/svg": "",
    "http://purl.org/dc/elements/1.1/": "dc", "http://creativecommons.org/ns#": "cc",
    "http://www.w3.org/1999/02/22-rdf-syntax-ns#": "rdf", "http://www.serif.com/": "serif",
    "http://www.bohemiancoding.com/sketch/ns": "sketch", "http://ns.adobe.com/AdobeIllustrator/10.0/": "i",
    "http://ns.adobe.com/AdobeSVGViewerExtensions/3.0/": "x", "http://ns.adobe.com/Graphs/1.0/": "graph",
    "http://ns.adobe.com/Variables/1.0/": "v", "http://ns.adobe.com/SaveForWeb/1.0/": "sfw",
    "http://ns.adobe.com/Extensibility/1.0/": "x",
}
_EDITOR_NS = {"inkscape": "Inkscape", "sodipodi": "Inkscape/Sodipodi", "serif": "Affinity Designer",
              "sketch": "Sketch", "i": "Adobe Illustrator", "sfw": "Adobe Illustrator"}
_PATH = re.compile(r"(?<![\w./:%-])(?:file:/{2,3})?(?:[A-Za-z]:[\\/]|\\\\[\w.$-]+\\|/(?:Users|home|Volumes|mnt|media)/)"
                   r"[^\"'<>|\n]{2,}")
_URL = re.compile(r"""(?:url\(\s*['"]?|@import\s+['"]?)((?:https?:)?//[^'")\s]+)""", re.I)
_DATA_URI = re.compile(r"^\s*data:([\w/+.-]+)?((?:;[\w-]+=[^;,]*)*)(;base64)?,", re.I)
_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp", "image/svg+xml": "svg",
        "font/woff2": "woff2", "font/woff": "woff", "application/font-woff": "woff", "font/ttf": "ttf"}


def _short(tag: str) -> str:
    if tag.startswith("{"):
        ns, _, local = tag[1:].partition("}")
        pre = _NS.get(ns, ns)
        return f"{pre}:{local}" if pre else local
    return tag


def load_svg(data: bytes) -> str:
    if data[:2] == b"\x1f\x8b":
        data = gzip.GzipFile(fileobj=__import__("io").BytesIO(data)).read(MAX_SVG + 1)[:MAX_SVG]
    for bom, enc in ((b"\xef\xbb\xbf", "utf-8"), (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")):
        if data.startswith(bom):
            return data[len(bom):].decode(enc, "replace")
    return data.decode("utf-8", "replace")


class SvgTraces:
    name = "SVG-Spuren"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "svg" and 0 < f.size <= MAX_SVG

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        text = load_svg(bytes(f.data[:MAX_SVG]))
        editors: dict[str, str] = {}
        paths: list[str] = []
        external: list[str] = []
        scripts = 0
        data_uris: list[tuple[str, str]] = []

        # Kommentare und XML-Deklarationen (vor dem Parsen, Illustrator schreibt „Generator: …“ in einen Kommentar)
        for m in re.finditer(r"<!--(.*?)-->", text, re.S):
            c = m.group(1).strip()
            if not c:
                continue
            gen = re.search(r"Generator:\s*([^,\n]+)", c) or re.search(r"Created with ([^\n(]+)", c)
            if gen:
                editors.setdefault("Kommentar", gen.group(1).strip())
            r.add(GROUP, "Kommentar", c[:4000], risk=RISK_WARN if not gen else RISK_INFO,
                  cat=CAT_TEXT if not gen else CAT_SOFTWARE)
        try:
            parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=False))
            root = ET.fromstring(text, parser=parser)
        except ET.ParseError as e:
            r.add(GROUP, "Hinweis", f"SVG nicht vollständig lesbar ({e}); nur Textsuche")
            root = None

        if root is not None:
            used_ns = {_short(el.tag).partition(":")[0] for el in root.iter() if ":" in _short(el.tag)}
            for el in root.iter():
                tag = _short(el.tag)
                if tag == "script":
                    scripts += 1
                for k, v in el.attrib.items():
                    used_ns.add(_short(k).partition(":")[0])
                    self._attr(tag, _short(k), v, r, editors, paths, external, data_uris)
                    if _short(k).lower().startswith("on"):
                        scripts += 1
                if tag in ("title", "desc") and (el.text or "").strip() and el is not root:
                    r.add(GROUP, "Titel" if tag == "title" else "Beschreibung", el.text.strip()[:4000],
                          risk=RISK_WARN, cat=CAT_TEXT)
                if tag.startswith(("dc:", "cc:")) and tag not in ("cc:Work", "dc:format", "dc:type"):
                    val = " ".join(x.strip() for x in el.itertext() if x.strip()) or \
                        el.attrib.get("{http://www.w3.org/1999/02/22-rdf-syntax-ns#}resource", "")
                    if val:
                        label = {"dc:creator": "Urheber", "dc:title": "Titel", "dc:date": "Datum",
                                 "dc:rights": "Rechte", "dc:publisher": "Herausgeber", "dc:contributor": "Mitwirkende",
                                 "dc:description": "Beschreibung", "dc:subject": "Schlagwörter", "dc:source": "Quelle",
                                 "cc:license": "Lizenz", "cc:Agent": "Person", "dc:language": "Sprache",
                                 "dc:identifier": "Kennung"}.get(tag, tag)
                        personal = tag in ("dc:creator", "dc:rights", "dc:publisher", "dc:contributor", "cc:Agent",
                                           "dc:description", "dc:title", "dc:source")
                        r.add(GROUP, f"Metadaten: {label}", val[:4000], key=tag,
                              risk=RISK_WARN if personal else RISK_INFO,
                              cat=(CAT_PERSON if tag in _PERSON_DC else CAT_TEXT) if personal else "")
                if tag == "style" and el.text:
                    for u in _URL.findall(el.text):
                        external.append(u)
            for pre in used_ns:
                if pre in _EDITOR_NS:
                    editors.setdefault(pre, _EDITOR_NS[pre])
        else:
            for m in re.finditer(r"""(?:xlink:)?href\s*=\s*["']([^"']+)["']""", text):
                self._attr("?", "href", html.unescape(m.group(1)), r, editors, paths, external, data_uris)
            scripts += len(re.findall(r"<script\b", text, re.I))
        for m in _PATH.finditer(text):
            p = html.unescape(m.group(0)).strip()
            if p not in paths and not p.startswith(("//", "http")):
                paths.append(p)
        for u in _URL.findall(text):
            if u not in external:
                external.append(u)

        if editors:
            r.add(GROUP, "Erstellt mit", ", ".join(dict.fromkeys(editors.values())), risk=RISK_INFO, cat=CAT_SOFTWARE)
        for p in paths[:50]:
            r.add(GROUP, "Pfad", p, risk=RISK_WARN, note="Pfad auf dem Rechner des Erstellers (oft mit Benutzername)")
        if paths:
            r.warnings.append(f"SVG enthält {len(paths)} Pfad(e) vom Rechner des Erstellers")
        ext = list(dict.fromkeys(external))
        for u in ext[:50]:
            r.add(GROUP, "Externer Verweis", u, risk=RISK_WARN,
                  note="wird beim Öffnen aus dem Internet geladen: der Server sieht, wann und von wo die Datei geöffnet wird")
        if ext:
            r.warnings.append(f"SVG lädt beim Öffnen {len(ext)} Inhalt(e) aus dem Internet (Öffnen nachverfolgbar)")
        if scripts:
            r.add(GROUP, "Skripte", f"{scripts} (script-Elemente oder on…-Attribute)", risk=RISK_WARN,
                  note="JavaScript läuft, wenn die Datei im Browser geöffnet wird")
            r.warnings.append("SVG enthält JavaScript")
        self._embedded(data_uris, f, ctx, r)
        return r

    @staticmethod
    def _attr(tag: str, key: str, v: str, r: AnalyzerResult, editors: dict, paths: list, external: list,
              data_uris: list) -> None:
        low = key.lower()
        if key == "inkscape:version":
            editors["inkscape"] = f"Inkscape {v.split()[0]}" if v else "Inkscape"
        elif key in ("sodipodi:docname", "inkscape:export-filename", "sodipodi:absref", "inkscape:dataloss"):
            label = {"sodipodi:docname": "Original-Dateiname", "inkscape:export-filename": "Export-Datei",
                     "sodipodi:absref": "Absoluter Pfad (Bild)", "inkscape:dataloss": "Datenverlust-Hinweis"}[key]
            r.add(GROUP, label, v, key=key, risk=RISK_WARN, cat=CAT_TEXT,
                  note="Dateiname oder Pfad vom Rechner des Erstellers")
            if re.match(r"[A-Za-z]:[\\/]|/", v) and v not in paths:
                paths.append(v)
        elif key == "content" and tag == "svg" and "mxfile" in v[:200]:
            editors["drawio"] = "draw.io / diagrams.net"
            m = re.search(r'agent="([^"]*)"', html.unescape(v))
            if m:
                r.add(GROUP, "draw.io: Browser", m.group(1), risk=RISK_WARN,
                      note="Browser und Betriebssystem des Erstellers")
            m = re.search(r'modified="([^"]*)"', html.unescape(v))
            if m:
                r.add(GROUP, "draw.io: Geändert", m.group(1), risk=RISK_INFO)
            r.add(GROUP, "draw.io: Diagrammdaten", f"{len(v)} Zeichen eingebettet",
                  note="das bearbeitbare Diagramm steckt vollständig in der Datei")
        elif low.endswith("href") or low == "src":
            if _DATA_URI.match(v):
                data_uris.append((tag, v))
            elif re.match(r"(?:https?:)?//", v.strip(), re.I):
                external.append(v.strip())
            elif v.strip().lower().startswith("file:") or re.match(r"[A-Za-z]:[\\/]", v.strip()):
                paths.append(urllib.parse.unquote(v.strip()))
        elif low == "style":
            external += _URL.findall(v)
        elif key.startswith(("inkscape:", "sodipodi:")) and low.endswith(("filename", "path", "file")):
            r.add(GROUP, key, v, key=key, risk=RISK_WARN, cat=CAT_TEXT,
                  note="Dateiname oder Pfad vom Rechner des Erstellers")

    @staticmethod
    def _embedded(data_uris: list[tuple[str, str]], f: FileInput, ctx: Context, r: AnalyzerResult) -> None:
        lim = ctx.options.limits
        extract = ctx.options.recurse and f.depth < lim.max_depth
        for i, (tag, uri) in enumerate(data_uris[:lim.max_children], 1):
            m = _DATA_URI.match(uri)
            mime = (m.group(1) or "text/plain").lower()
            payload = uri[m.end():]
            try:
                raw = base64.b64decode(re.sub(r"\s+", "", payload), validate=False) if m.group(3) else \
                    urllib.parse.unquote_to_bytes(payload)
            except (binascii.Error, ValueError):
                continue
            name = f"eingebettet_{i}.{_EXT.get(mime, 'bin')}"
            r.add(GROUP, "Eingebettete Datei", f"{mime}, {len(raw)} Bytes (in <{tag}>)", key=name)
            if not extract or len(raw) > lim.max_child_size or ctx.extracted_total + len(raw) > lim.max_total_extracted:
                continue
            dst = ctx.new_temp_path(name)
            dst.write_bytes(raw)
            ctx.extracted_total += len(raw)
            r.children.append(EmbeddedItem(name, "SVG (data:-Adresse)", len(raw), path=dst))
