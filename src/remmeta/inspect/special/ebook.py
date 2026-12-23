"""E-Books: EPUB (OPF-Metadaten, Calibre-Spuren, Kopierschutz und Kaufdaten) und Kindle/Mobipocket (Kopfdaten).

**EPUB** ist ein ZIP mit einer OPF-Paketdatei. Darin stehen Titel, Autoren, Verlag, Kennungen und Zeiten, dazu
Spuren der Programme, die das Buch erzeugt oder bearbeitet haben. **Calibre** schreibt eigene Kennungen
(Buch-UUID und Nummer in der eigenen Bibliothek), den Zeitpunkt, an dem das Buch in die Bibliothek kam, eigene
Spalten (z. B. „gelesen“, Notizen) und Lesezeichen. Gekaufte Bücher tragen oft Käuferdaten: Adobe-DRM
(`rights.xml`, Konto-Kennung), Readium LCP (`license.lcpl`), Apple Books (`iTunesMetadata.plist` mit Apple-ID) oder
ein „weiches“ Wasserzeichen im Text („lizenziert für …“). Die Einträge selbst (Bilder, Schriften, XHTML) untersucht
die Struktur-Analyse rekursiv.

**MOBI/AZW/AZW3** (Kindle): PalmDB-Kopf (Name, Zeiten), MOBI-Kopf (Typ, Kodierung, Sprache, Kopierschutz) und die
EXTH-Einträge (Autor, Verlag, ASIN, Kindle-Dokumenttyp, Erstell-Programm, Wasserzeichen, Calibre-Kennung).
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import plistlib
import posixpath
import re
import struct
import urllib.parse
import zipfile
from collections import Counter
from typing import Any

from .. import fmt
from ..base import Context, FileInput, ZIP_ERRORS
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from ..sensitive import CAT_HIDDEN, CAT_LINK_ID, CAT_PERSON, CAT_SOFTWARE, CAT_TEXT, CAT_TIME
from .docutil import EMAIL_RE, attr, local, parse_xml, text_of

G_EPUB = "E-Book"
G_TECH = "E-Book: Aufbau"
G_BUY = "E-Book: Kauf und Kopierschutz"
G_CAL = "E-Book: Calibre"
G_MORE = "E-Book: weitere Metadaten"
G_MOBI = "Kindle-E-Book (MOBI)"
G_EXTH = "Kindle-E-Book: weitere EXTH-Einträge"

MAX_PART = 16 << 20  # größere OPF/NCX/XML-Teile nicht lesen
MAX_SCAN = 24 << 20  # Summe XHTML-Text für die Wasserzeichen-Suche
MAX_HTML_FILES = 400
MAX_EXTH_SAME = 25  # Einträge gleichen EXTH-Typs, die einzeln gezeigt werden

_ROLES = {"aut": "Autor", "edt": "Herausgeber", "ill": "Illustration", "trl": "Übersetzung", "bkp": "Hersteller (Programm)",
          "pbl": "Verlag", "nrt": "Erzähler", "ctb": "Mitwirkung", "cov": "Umschlag", "dsr": "Gestaltung",
          "aui": "Vorwort", "aft": "Nachwort", "ant": "Vorlage", "art": "Künstler", "pht": "Fotos", "red": "Redaktion",
          "mrk": "Auszeichnung (Markup)", "own": "Besitzer", "clb": "Mitarbeit"}
_DATE_EVENTS = {"publication": "Veröffentlicht", "creation": "Erstellt", "modification": "Geändert",
                "original-publication": "Erstveröffentlichung", "conversion": "Umgewandelt"}
_GENERATORS = [  # (Muster in Generator-/Mitwirkenden-Texten, Programm)
    (re.compile(r"calibre\s*\(?([\d.]+)?", re.I), "Calibre"), (re.compile(r"Sigil\s*(?:version)?\s*([\d.]+)?", re.I), "Sigil"),
    (re.compile(r"Adobe InDesign\s*([\w. ]+)?", re.I), "Adobe InDesign"), (re.compile(r"pandoc\s*([\d.]+)?", re.I), "Pandoc"),
    (re.compile(r"Vellum", re.I), "Vellum"), (re.compile(r"Atticus", re.I), "Atticus"), (re.compile(r"Reedsy", re.I), "Reedsy"),
    (re.compile(r"Pages|iBooks Author|Apple Books", re.I), "Apple Pages/iBooks Author"),
    (re.compile(r"Google Docs|Google Play", re.I), "Google Docs"), (re.compile(r"Writer2(?:LaTeX|xhtml)|LibreOffice|OpenOffice", re.I), "LibreOffice"),
    (re.compile(r"Microsoft.*Word|Word ?\d{4}", re.I), "Microsoft Word"), (re.compile(r"Pressbooks", re.I), "Pressbooks"),
    (re.compile(r"Draft2Digital", re.I), "Draft2Digital"), (re.compile(r"Scrivener", re.I), "Scrivener"),
    (re.compile(r"Jutoh", re.I), "Jutoh"), (re.compile(r"ePubLibre|EPL", re.I), "ePubLibre"),
    (re.compile(r"Kindle ?Create", re.I), "Kindle Create"), (re.compile(r"kindlegen", re.I), "KindleGen"),
    (re.compile(r"Booktype", re.I), "Booktype"), (re.compile(r"Ebook-?Converter|EPUB ?Converter", re.I), "Online-Konverter"),
    (re.compile(r"Pubcoder", re.I), "PubCoder"), (re.compile(r"Readium", re.I), "Readium"),
    (re.compile(r"QuarkXPress", re.I), "QuarkXPress"), (re.compile(r"Affinity Publisher", re.I), "Affinity Publisher"),
]
# „Weiche“ Wasserzeichen: Käuferangaben im Buchtext (Händler wie Thalia, Hugendubel, beam, Bookwire …)
_WATERMARK = re.compile(
    r"(?:lizen[sz]iert\s+(?:für|an)|licen[sc]ed\s+to|personalisiert(?:e|es)?\s+(?:für|E-?Book)|Wasserzeichen|watermark|"
    r"dieses\s+E-?Book\s+(?:ist|wurde)\s+(?:für|von)|gekauft\s+von|purchased\s+by|Transaktions?(?:-?ID|nummer)|"
    r"Bestell(?:nummer|-?Nr)|Order\s*(?:ID|No))[^<]{0,160}", re.I)
# Starke Muster zählen immer; schwache Wörter („Bestellnummer“, „Wasserzeichen“, „gekauft von“ …) kommen auch in
# Romanen vor und zählen nur, wenn in der Fundstelle eine Kennung (E-Mail, lange Zahl, Buchstaben-Ziffern-Code) steht.
_WM_STRONG = re.compile(r"lizen[sz]iert\s+(?:für|an)|licen[sc]ed\s+to|personalisiert|dieses\s+E-?Book\s+(?:ist|wurde)",
                        re.I)
_WM_ID = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+|\d{5,}|\b(?=[A-Za-z0-9-]*\d)(?=[A-Za-z0-9-]*[A-Za-z])[A-Za-z0-9-]{8,}\b")
_REMOTE_SRC = re.compile(rb"<(?:img|image|link|script|audio|video|source|iframe|embed|object)\b[^>]{0,500}?"
                         rb"(?:src|href|data|xlink:href)\s*=\s*[\"'](https?://[^\"'\s>]{1,300})", re.I)
_HTML_TAG = re.compile(rb"<[^>]{0,2000}>")


def _is_watermark(snippet: str) -> bool:
    return bool(_WM_STRONG.search(snippet) or _WM_ID.search(snippet[:200]))


def _remote(r: AnalyzerResult, urls: list[str], where: str) -> None:
    hosts = Counter(urllib.parse.urlsplit(u).hostname or "?" for u in urls)
    r.add(G_TECH, "Lädt Inhalte aus dem Internet", f"{len(urls)} Verweise {where}: "
          + ", ".join(f"{h} ({n})" if n > 1 else h for h, n in hosts.most_common(6)),
          risk=RISK_INFO,
          note="das Lese-Programm ruft diese Adressen beim Öffnen ab; der Server sieht dann, wann und von wo "
               "das Buch gelesen wird")
_META_GEN = re.compile(rb"<meta\s[^>]*name=[\"'](?:generator|Generator)[\"'][^>]*content=[\"']([^\"']{1,200})", re.I)
_META_GEN2 = re.compile(rb"<meta\s[^>]*content=[\"']([^\"']{1,200})[\"'][^>]*name=[\"']generator[\"']", re.I)


def _read(zf: zipfile.ZipFile, name: str, cap: int = MAX_PART) -> bytes | None:
    try:
        zi = zf.getinfo(name)
    except KeyError:
        return None
    if zi.file_size > cap or zi.flag_bits & 1:
        return None
    try:
        return zf.read(zi)
    except ZIP_ERRORS:
        return None


def _find(names: list[str], lower: str) -> str | None:
    return next((n for n in names if n.lower() == lower), None)


def _gen_tools(texts: list[str]) -> list[str]:
    out: list[str] = []
    for text in texts:
        for pat, label in _GENERATORS:
            m = pat.search(text)
            if m and not any(x.startswith(label) for x in out):
                ver = (m.group(1) or "").strip() if m.groups() else ""
                out.append(f"{label} {ver}".strip())
    return out


def _ident_kind(scheme: str, value: str, el_id: str) -> tuple[str, str, str, str]:
    """(Bezeichnung, Risiko, Kategorie, Erklärung) einer dc:identifier."""
    s, v, i = scheme.lower(), value.lower(), el_id.lower()
    if s == "calibre" or i == "calibre_id" or v.startswith("calibre:"):
        return ("Calibre-Buchkennung", RISK_INFO, CAT_LINK_ID,
                "Kennung (UUID) bzw. Nummer des Buchs in der Calibre-Bibliothek, aus der es stammt")
    if s == "uuid" or i == "uuid_id" or v.startswith("urn:uuid:"):
        return ("UUID", RISK_INFO, CAT_LINK_ID, "verbindet Fassungen desselben Buchs")
    if s == "isbn" or v.startswith(("urn:isbn:", "isbn:")) or re.fullmatch(r"97[89][\d-]{10,14}", v):
        return "ISBN", "", "", ""
    if s in ("mobi-asin", "amazon", "asin") or v.startswith(("urn:asin", "asin:")):
        return "Amazon-ASIN", RISK_INFO, CAT_LINK_ID, "Artikelnummer bei Amazon"
    if s in ("google",) or v.startswith("google:"):
        return "Google-Books-Kennung", RISK_INFO, CAT_LINK_ID, ""
    if s in ("doi",) or v.startswith(("doi:", "urn:doi:")):
        return "DOI", "", "", ""
    return (f"Kennung ({scheme})" if scheme else "Kennung"), RISK_INFO, CAT_LINK_ID, ""


def _calibre_user_meta(r: AnalyzerResult, raw: str) -> None:
    """Eigene Calibre-Spalten (JSON): Name und Wert jeder Spalte."""
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        r.add(G_CAL, "Eigene Spalten (roh)", raw[:600], risk=RISK_WARN, cat=CAT_TEXT)
        return
    items = data.items() if isinstance(data, dict) else []
    for key, col in items:
        if not isinstance(col, dict):
            continue
        val = col.get("#value#")
        if val in (None, "", [], {}):
            continue
        label = col.get("name") or key
        if isinstance(val, list):
            val = ", ".join(map(str, val))
        r.add(G_CAL, f"Eigene Spalte „{label}“", str(val)[:600], key=f"calibre:user_metadata:{key}",
              risk=RISK_WARN, cat=CAT_TEXT, note="selbst angelegte Spalte in Calibre, z. B. gelesen, Notiz, Bewertung")


def _calibre_bookmarks(r: AnalyzerResult, raw: bytes) -> None:
    text = raw.decode("utf-8", "replace")
    head, _, body = text.partition("\n")
    marks: list[Any] = []
    if head.strip().startswith("encoding=json+base64"):
        try:
            marks = json.loads(base64.b64decode(body.strip()))
        except (ValueError, TypeError):
            marks = []
    if not isinstance(marks, list) or not marks:
        r.add(G_CAL, "Lesezeichen", f"vorhanden ({fmt.size(len(raw))})", risk=RISK_INFO, cat=CAT_TEXT)
        return
    titles = [str(m.get("title", "?")) for m in marks if isinstance(m, dict)]
    r.add(G_CAL, "Lesezeichen", f"{len(marks)}: " + ", ".join(titles[:12]), risk=RISK_WARN, cat=CAT_TEXT,
          note="Leseposition und Lesezeichen aus dem Calibre-Betrachter (META-INF/calibre_bookmarks.txt)")


def _itunes(r: AnalyzerResult, raw: bytes) -> None:
    try:
        pl = plistlib.loads(raw)
    except (plistlib.InvalidFileException, ValueError, TypeError, OverflowError):
        r.add(G_BUY, "Apple-Books-Kaufdaten", f"vorhanden ({fmt.size(len(raw))}), nicht lesbar", risk=RISK_INFO)
        return
    if not isinstance(pl, dict):
        return
    acc = (pl.get("com.apple.iTunesStore.downloadInfo") or {}).get("accountInfo") or {}
    for key, label in (("apple-id", "Apple-ID des Käufers"), ("AppleID", "Apple-ID des Käufers")):
        for d in (pl, acc):
            if d.get(key):
                r.add(G_BUY, label, str(d[key]), risk=RISK_WARN, cat=CAT_PERSON)
    name = " ".join(str(acc.get(k, "")) for k in ("FirstName", "LastName")).strip()
    if name:
        r.add(G_BUY, "Name des Käufers", name, risk=RISK_WARN, cat=CAT_PERSON)
    if acc.get("DSPersonID"):
        r.add(G_BUY, "Apple-Konto-Nummer (DSPersonID)", str(acc["DSPersonID"]), risk=RISK_WARN, cat=CAT_PERSON)
    for key, label in (("purchaseDate", "Kaufdatum"), ("releaseDate", "Erscheinungsdatum")):
        v = pl.get(key) or (pl.get("com.apple.iTunesStore.downloadInfo") or {}).get(key)
        if v:
            r.add(G_BUY, label, str(v), risk=RISK_INFO if key == "purchaseDate" else "",
                  cat=CAT_TIME if key == "purchaseDate" else "")
    for key, label in (("itemId", "Apple-Artikelnummer"), ("itemName", "Titel (Apple)"), ("artistName", "Autor (Apple)"),
                       ("bookType", "Art")):
        if pl.get(key):
            r.add(G_BUY, label, str(pl[key])[:300])


def _rights_xml(r: AnalyzerResult, raw: bytes) -> None:
    root = parse_xml(raw)
    if root is None:
        return
    for el in root.iter():
        tag = local(el.tag)
        val = (el.text or "").strip()
        if not val:
            continue
        if tag == "user":
            r.add(G_BUY, "Adobe-Konto des Käufers", val, risk=RISK_WARN, cat=CAT_PERSON,
                  note="Kennung der Adobe-ID, mit der das Buch gekauft bzw. geladen wurde (Adobe Digital Editions)")
        elif tag == "operatorURL":
            r.add(G_BUY, "Händler-Server (Adobe)", val, risk=RISK_INFO, cat=CAT_PERSON)
        elif tag == "fulfillment":
            r.add(G_BUY, "Auslieferungs-Kennung", val, risk=RISK_INFO, cat=CAT_LINK_ID)
        elif tag == "resource":
            r.add(G_BUY, "Buch-Kennung (Adobe)", val, risk=RISK_INFO, cat=CAT_LINK_ID)
        elif tag == "device":
            r.add(G_BUY, "Gerät (Adobe)", val, risk=RISK_WARN, cat=CAT_LINK_ID)
        elif tag in ("until", "expiration"):
            r.add(G_BUY, "Leihfrist bis", val, risk=RISK_INFO, cat=CAT_TIME)


def _lcp(r: AnalyzerResult, raw: bytes) -> None:
    try:
        lic = json.loads(raw)
    except ValueError:
        return
    if not isinstance(lic, dict):
        return
    r.add(G_BUY, "Kopierschutz", "Readium LCP", risk=RISK_INFO)
    prov = lic.get("provider")
    if prov:
        r.add(G_BUY, "Anbieter (LCP)", str(prov), risk=RISK_INFO, cat=CAT_PERSON)
    for k, label in (("issued", "Lizenz ausgestellt"), ("updated", "Lizenz geändert")):
        if lic.get(k):
            r.add(G_BUY, label, str(lic[k]), risk=RISK_INFO, cat=CAT_TIME)
    user = lic.get("user") or {}
    if isinstance(user, dict):
        if user.get("id"):
            r.add(G_BUY, "Kundenkennung (LCP)", str(user["id"]), risk=RISK_WARN, cat=CAT_PERSON)
        for k in ("email", "name"):
            if user.get(k):
                enc = k in (user.get("encrypted") or [])
                r.add(G_BUY, {"email": "E-Mail (LCP)", "name": "Name (LCP)"}[k],
                      "verschlüsselt" if enc else str(user[k]), risk=RISK_INFO if enc else RISK_WARN, cat=CAT_PERSON)
    hint = ((lic.get("encryption") or {}).get("user_key") or {}).get("text_hint")
    if hint:
        r.add(G_BUY, "Passwort-Hinweis (LCP)", str(hint)[:300], risk=RISK_WARN, cat=CAT_TEXT,
              note="vom Händler gesetzter Hinweis auf das Passwort, oft Kundendaten")
    rights = lic.get("rights") or {}
    if isinstance(rights, dict) and rights.get("end"):
        r.add(G_BUY, "Leihfrist bis", str(rights["end"]), risk=RISK_INFO, cat=CAT_TIME)


def _encryption(r: AnalyzerResult, raw: bytes) -> tuple[int, int]:
    """(verschleierte Schriften, wirklich verschlüsselte Dateien)."""
    root = parse_xml(raw)
    if root is None:
        return 0, 0
    obf = enc = 0
    for el in root.iter():
        if local(el.tag) == "EncryptionMethod":
            alg = attr(el, "Algorithm") or ""
            if "idpf.org/2008/embedding" in alg or "ns.adobe.com/pdf/enc#RC" in alg:
                obf += 1
            else:
                enc += 1
    return obf, enc


class EpubDetails:
    """EPUB: OPF-Metadaten, Calibre, Erstell-Programm, Kopierschutz, Käuferdaten, Wasserzeichen."""

    name = "E-Book (EPUB)"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "epub"

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        try:
            zf = zipfile.ZipFile(f.path)
        except ZIP_ERRORS as e:
            r.add(G_EPUB, "Hinweis", f"nicht lesbar: {e}")
            return r
        with zf:
            self._epub(r, zf)
        return r

    def _epub(self, r: AnalyzerResult, zf: zipfile.ZipFile) -> None:
        infos = zf.infolist()
        names = [zi.filename for zi in infos]
        gens: list[str] = []

        # mimetype: erster Eintrag, unkomprimiert (Vorgabe der EPUB-Norm)
        first = infos[0] if infos else None
        if first is None or first.filename != "mimetype" or first.compress_type != zipfile.ZIP_STORED:
            r.add(G_TECH, "mimetype-Eintrag", "nicht normgerecht (nicht zuerst oder komprimiert)",
                  note="typisch für Bücher, die mit einem gewöhnlichen ZIP-Programm neu gepackt wurden")

        container = _read(zf, "META-INF/container.xml")
        opf_paths: list[str] = []
        root = parse_xml(container) if container else None
        if root is not None:
            opf_paths = [attr(el, "full-path") for el in root.iter() if local(el.tag) == "rootfile" and attr(el, "full-path")]
        if not opf_paths:
            opf_paths = [n for n in names if n.lower().endswith(".opf")][:1]
        if len(opf_paths) > 1:
            r.add(G_TECH, "Paketdateien (Fassungen)", ", ".join(opf_paths[:6]))
        opf_path, pkg = None, None
        for cand in opf_paths:  # erste lesbare Paketdatei (container.xml kann auf fehlende verweisen)
            opf = _read(zf, cand)
            pkg = parse_xml(opf) if opf else None
            if pkg is not None:
                opf_path = cand
                break
        if pkg is None:
            r.add(G_EPUB, "Hinweis", "keine lesbare OPF-Paketdatei gefunden")
        else:
            r.add(G_TECH, "Paketdatei", opf_path)
            gens += self._opf(r, pkg, opf_path, zf, names)

        # Kopierschutz, Kauf, Calibre-Reste
        enc_raw = _read(zf, "META-INF/encryption.xml")
        if enc_raw:
            obf, enc = _encryption(r, enc_raw)
            if obf:
                r.add(G_TECH, "Verschleierte Schriften", f"{obf} (IDPF/Adobe-Verfahren)",
                      note="nur gegen einfaches Herauskopieren; die eingebetteten Schriften sind so nicht direkt lesbar")
            if enc:
                r.add(G_BUY, "Kopierschutz (DRM)", f"{enc} verschlüsselte Dateien", risk=RISK_INFO,
                      note="Inhalt nur mit dem Schlüssel des Käufers lesbar; die eingebetteten Dateien sind daher "
                           "nicht auswertbar")
                r.warnings.append("E-Book mit Kopierschutz: Inhalt verschlüsselt, nur Kopfdaten auswertbar")
        rights = _read(zf, "META-INF/rights.xml")
        if rights:
            r.add(G_BUY, "Kopierschutz", "Adobe ADEPT (rights.xml)", risk=RISK_INFO)
            _rights_xml(r, rights)
        lcp = _read(zf, "META-INF/license.lcpl")
        if lcp:
            _lcp(r, lcp)
        it = _read(zf, "iTunesMetadata.plist")
        if it:
            _itunes(r, it)
        bm = _read(zf, "META-INF/calibre_bookmarks.txt")
        if bm:
            _calibre_bookmarks(r, bm)
        extras = [n for n in names if n.lower() in ("itunesartwork", "meta-inf/com.apple.ibooks.display-options.xml",
                                                     "page-map.xml", "meta-inf/manifest.xml", "meta-inf/signatures.xml",
                                                     "meta-inf/metadata.xml")]
        if extras:
            r.add(G_TECH, "Zusatzdateien", ", ".join(extras))
        if _find(names, "meta-inf/signatures.xml"):
            r.add(G_TECH, "Signatur", "META-INF/signatures.xml vorhanden", risk=RISK_INFO)

        # XHTML: Generator-Angaben, Kobo, Wasserzeichen
        html = [zi for zi in infos if zi.filename.lower().endswith((".xhtml", ".html", ".htm")) and not zi.flag_bits & 1]
        scanned = 0
        hits: list[tuple[str, str]] = []
        remote: list[str] = []
        mails: Counter[str] = Counter()
        kobo = False
        for zi in html[:MAX_HTML_FILES]:
            if scanned >= MAX_SCAN or zi.file_size > MAX_PART:
                break
            raw = _read(zf, zi.filename)
            if raw is None:
                continue
            scanned += len(raw)
            for m in (_META_GEN.search(raw[:8192]), _META_GEN2.search(raw[:8192])):
                if m:
                    gens.append(m.group(1).decode("utf-8", "replace"))
            if b"koboSpan" in raw:
                kobo = True
            if b"calibre" in raw[:4096] or b"calibre_link-" in raw:
                gens.append("calibre")
            remote += [m.decode("utf-8", "replace") for m in _REMOTE_SRC.findall(raw)]
            text = _HTML_TAG.sub(b" ", raw).decode("utf-8", "replace")
            for m in _WATERMARK.finditer(text):
                if _is_watermark(m.group(0)):
                    hits.append((zi.filename, " ".join(m.group(0).split())[:200]))
            for m in EMAIL_RE.finditer(text):
                mails[m.group(0)] += 1
            for m in re.finditer(r"<!--(.{3,300}?)-->", raw.decode("utf-8", "replace"), re.S):
                c = " ".join(m.group(1).split())
                if (_WATERMARK.search(c) and _is_watermark(c)) or EMAIL_RE.search(c):
                    hits.append((zi.filename, f"(Kommentar) {c[:200]}"))
        if html:
            r.add(G_TECH, "Textdateien (XHTML)", fmt.num(len(html)))
        if remote:
            _remote(r, remote, "im Text (Bilder, Stile, Skripte)")
        if kobo:
            r.add(G_TECH, "Kobo-Aufbereitung", "koboSpan-Markierungen (Kepub)", risk=RISK_INFO, cat=CAT_SOFTWARE,
                  note="das Buch lief durch die Kobo-Software oder einen Kobo-Reader")
        for name, text in hits[:12]:
            r.add(G_BUY, "Mögliches Wasserzeichen", f"{text} ({name})", risk=RISK_WARN, cat=CAT_HIDDEN,
                  note="Händler schreiben Käuferdaten oft unauffällig in den Text („weiches DRM“)")
        if len(hits) > 12:
            r.add(G_BUY, "…", f"weitere {len(hits) - 12} Fundstellen")
        if mails:
            r.add(G_EPUB, "E-Mail-Adressen im Text", ", ".join(f"{m} ({n}×)" if n > 1 else m
                                                               for m, n in mails.most_common(8)),
                  risk=RISK_WARN, cat=CAT_PERSON, note="kann auch Kontakt von Verlag oder Autor sein")
        for t in _gen_tools(gens):
            r.add(G_EPUB, "Erstellt/bearbeitet mit (Vermutung)", t, risk=RISK_INFO, cat=CAT_SOFTWARE,
                  note="aus Generator-Angaben, Mitwirkenden und typischen Spuren im Text")

    def _opf(self, r: AnalyzerResult, pkg, opf_path: str, zf: zipfile.ZipFile, names: list[str]) -> list[str]:
        gens: list[str] = []
        ver = attr(pkg, "version") or "?"
        r.add(G_TECH, "EPUB-Version", ver)
        uid_ref = attr(pkg, "unique-identifier") or ""
        meta_el = next((el for el in pkg if local(el.tag) == "metadata"), None)
        if meta_el is None:
            meta_el = pkg
        # EPUB 3: <meta refines="#id" property="role">aut</meta>
        refines: dict[str, dict[str, str]] = {}
        for el in meta_el.iter():
            if local(el.tag) == "meta" and attr(el, "refines") and attr(el, "property"):
                refines.setdefault(attr(el, "refines").lstrip("#"), {})[attr(el, "property")] = (el.text or "").strip()
        for el in meta_el.iter():
            tag = local(el.tag)
            if not isinstance(el.tag, str):
                continue
            val = (el.text or "").strip()
            el_id = attr(el, "id") or ""
            ref = refines.get(el_id, {})
            if tag in ("title", "subject", "description", "language", "rights", "source", "type", "coverage",
                       "relation", "format", "publisher") and val:
                label = {"title": "Titel", "subject": "Schlagwort", "description": "Beschreibung", "language": "Sprache",
                         "rights": "Rechte", "source": "Quelle", "type": "Art", "coverage": "Geltungsbereich",
                         "relation": "Bezug", "format": "Format", "publisher": "Verlag"}[tag]
                risk, cat = {"title": (RISK_INFO, CAT_TEXT), "description": (RISK_INFO, CAT_TEXT),
                             "publisher": (RISK_WARN, CAT_PERSON), "rights": (RISK_INFO, CAT_PERSON),
                             "source": (RISK_INFO, CAT_TEXT)}.get(tag, ("", ""))
                if tag == "description":
                    val = re.sub(r"<[^>]+>", " ", val)
                    val = " ".join(val.split())[:1200]
                r.add(G_EPUB, label, val, key=f"dc:{tag}", risk=risk, cat=cat)
            elif tag in ("creator", "contributor") and val:
                role = attr(el, "role") or ref.get("role", "")
                file_as = attr(el, "file-as") or ref.get("file-as", "")
                label = _ROLES.get(role, "Autor" if tag == "creator" else "Mitwirkung")
                is_tool = role == "bkp" or bool(re.search(r"calibre|sigil|kindlegen|https?://", val, re.I))
                if is_tool:
                    gens.append(val)
                r.add(G_EPUB, label, val, key=f"dc:{tag}", risk=RISK_INFO if is_tool else RISK_WARN,
                      cat=CAT_SOFTWARE if is_tool else CAT_PERSON,
                      note=f"sortiert als „{file_as}“" if file_as and file_as != val else "")
            elif tag == "date" and val:
                event = attr(el, "event") or ""
                r.add(G_EPUB, _DATE_EVENTS.get(event, "Datum" + (f" ({event})" if event else "")), val, key="dc:date",
                      risk=RISK_INFO, cat=CAT_TIME)
            elif tag == "identifier" and val:
                scheme = attr(el, "scheme") or ref.get("identifier-type", "")
                label, risk, cat, note = _ident_kind(scheme, val, el_id)
                if el_id and el_id == uid_ref:
                    note = (note + "; " if note else "") + "Haupt-Kennung des Buchs"
                g = G_CAL if label.startswith("Calibre") else G_EPUB
                r.add(g, label, val, key="dc:identifier", risk=risk, cat=cat, note=note)
            elif tag == "meta":
                self._meta(r, el, gens)
        # Manifest und Spine
        manifest = next((el for el in pkg if local(el.tag) == "manifest"), None)
        if manifest is not None:
            items = [el for el in manifest if local(el.tag) == "item"]
            types = Counter((attr(el, "media-type") or "?").split(";")[0] for el in items)
            short = {"application/xhtml+xml": "XHTML", "image/jpeg": "JPEG", "image/png": "PNG", "image/gif": "GIF",
                     "image/svg+xml": "SVG", "text/css": "CSS", "application/x-dtbncx+xml": "NCX"}
            r.add(G_TECH, "Inhalt laut Manifest", ", ".join(f"{short.get(t, t)} {n}" for t, n in types.most_common(10))
                  or "leer")
            remote = [attr(el, "href") for el in items if re.match(r"https?://", attr(el, "href") or "", re.I)]
            if remote:
                _remote(r, remote, "im Manifest")
            fonts = [attr(el, "href") for el in items if "font" in (attr(el, "media-type") or "")
                     or (attr(el, "href") or "").lower().endswith((".ttf", ".otf", ".woff", ".woff2"))]
            if fonts:
                r.add(G_TECH, "Eingebettete Schriften", ", ".join(posixpath.basename(x) for x in fonts[:12] if x))
            cover = next((el for el in items if "cover-image" in (attr(el, "properties") or "")), None)
            if cover is not None:
                r.add(G_TECH, "Titelbild", attr(cover, "href"))
            ncx = next((el for el in items if attr(el, "media-type") == "application/x-dtbncx+xml"), None)
            if ncx is not None:
                self._ncx(r, zf, posixpath.join(posixpath.dirname(opf_path), attr(ncx, "href") or ""), gens)
            missing = [attr(el, "href") for el in items
                       if attr(el, "href") and posixpath.normpath(posixpath.join(
                           posixpath.dirname(opf_path), urllib.parse.unquote(attr(el, "href").split("#")[0]))) not in names
                       and not re.match(r"[a-z]+:", attr(el, "href") or "")]
            if missing:
                r.add(G_TECH, "Fehlende Dateien", ", ".join(missing[:8]),
                      note="im Manifest genannt, aber nicht im Buch (z. B. beim Bearbeiten entfernt)")
        spine = next((el for el in pkg if local(el.tag) == "spine"), None)
        if spine is not None:
            r.add(G_TECH, "Lesereihenfolge", f"{sum(1 for el in spine if local(el.tag) == 'itemref')} Teile"
                  + (f", Leserichtung {attr(spine, 'page-progression-direction')}"
                     if attr(spine, "page-progression-direction") else ""))
        # Kommentare in der OPF (Programme hinterlassen dort manchmal Hinweise)
        for c in pkg.iter():
            if not isinstance(c.tag, str) and c.text and c.text.strip():
                r.add(G_MORE, "Kommentar in der OPF", " ".join(c.text.split())[:400], risk=RISK_INFO, cat=CAT_TEXT)
        return gens

    def _meta(self, r: AnalyzerResult, el, gens: list[str]) -> None:
        name = attr(el, "name") or attr(el, "property") or ""
        content = attr(el, "content")
        if content is None:
            content = (el.text or "").strip()
        if not name or attr(el, "refines"):  # Verfeinerungen (Rolle, Sortiername …) wertet _opf aus
            return
        lname = name.lower()
        if lname in ("calibre:timestamp",):
            r.add(G_CAL, "In die Calibre-Bibliothek aufgenommen", content, key=name, risk=RISK_INFO, cat=CAT_TIME,
                  note="Zeitpunkt, an dem das Buch der Bibliothek hinzugefügt wurde")
        elif lname == "calibre:user_metadata" or lname.startswith("calibre:user_metadata:"):
            if lname.startswith("calibre:user_metadata:"):
                key = name.split(":", 2)[2]
                try:
                    col = json.loads(content)
                    content = json.dumps({key: col})
                except ValueError:
                    pass
            _calibre_user_meta(r, content)
        elif lname == "calibre:user_categories":
            if content.strip() not in ("{}", ""):
                r.add(G_CAL, "Eigene Kategorien", content[:600], key=name, risk=RISK_WARN, cat=CAT_TEXT)
        elif lname == "calibre:author_link_map":
            try:
                links = {k: v for k, v in json.loads(content).items() if v}
            except (ValueError, AttributeError):
                links = {}
            if links:
                r.add(G_CAL, "Autoren-Links", ", ".join(f"{k}: {v}" for k, v in links.items())[:600], key=name)
        elif lname.startswith("calibre:"):
            label = {"calibre:title_sort": "Titel zum Sortieren", "calibre:series": "Reihe",
                     "calibre:series_index": "Band", "calibre:rating": "Eigene Bewertung",
                     "calibre:annotation": "Anmerkung"}.get(lname, name)
            risky = lname in ("calibre:rating", "calibre:annotation")
            r.add(G_CAL, label, content[:600], key=name, risk=RISK_WARN if risky else "",
                  cat=CAT_TEXT if risky else "",
                  note="selbst vergebene Bewertung (0–10)" if lname == "calibre:rating" else "")
        elif lname in ("dcterms:modified", "modified"):
            r.add(G_EPUB, "Zuletzt geändert (dcterms)", content, key=name, risk=RISK_INFO, cat=CAT_TIME)
        elif lname in ("generator", "sigil version", "ibooks:version") or "generator" in lname:
            gens.append(f"{name} {content}" if lname == "sigil version" else content)
            r.add(G_EPUB, "Erzeugt mit (Angabe)", f"{content}" + (f" ({name})" if lname != "generator" else ""),
                  key=name, risk=RISK_INFO, cat=CAT_SOFTWARE)
        elif lname == "cover":
            return
        elif lname.startswith(("rendition:", "ibooks:", "schema:", "a11y:", "dcterms:conformsto")):
            if content:
                r.add(G_MORE, name, content[:300], key=name)
        elif lname == "belongs-to-collection":
            r.add(G_EPUB, "Reihe", content, key=name)
        elif content:
            r.add(G_MORE, name, content[:600], key=name, risk=RISK_INFO, cat=CAT_TEXT)

    def _ncx(self, r: AnalyzerResult, zf: zipfile.ZipFile, path: str, gens: list[str]) -> None:
        root = parse_xml(_read(zf, posixpath.normpath(path)) or b"")
        if root is None:
            return
        for el in root.iter():
            if local(el.tag) == "meta":
                name, content = attr(el, "name") or "", attr(el, "content") or ""
                if name == "dtb:uid" and content:
                    r.add(G_TECH, "Kennung im Inhaltsverzeichnis (NCX)", content, risk=RISK_INFO, cat=CAT_LINK_ID)
                elif name in ("dtb:generator", "generator") and content:
                    gens.append(content)
            elif local(el.tag) == "docAuthor":
                txt = text_of(el, 300)
                if txt:
                    r.add(G_EPUB, "Autor (NCX)", txt, risk=RISK_WARN, cat=CAT_PERSON)


# --- MOBI / AZW / PalmDOC --------------------------------------------------------------------------------------------

_MOBI_TYPES = {2: "Mobipocket-Buch", 3: "PalmDOC", 4: "Audio", 232: "Mobipocket (KindleGen 1.2)",
               248: "KF8 (KindleGen 2)", 257: "Zeitungsartikel", 258: "Zeitung", 259: "Zeitschrift", 513: "PICS",
               514: "Word", 515: "XLS", 516: "PPT", 517: "Text", 518: "HTML"}
_ENCODINGS = {1252: "Windows-1252", 65001: "UTF-8"}
_CREATORS = {1: "mobigen", 2: "Mobipocket Creator", 200: "KindleGen (Windows)", 201: "KindleGen (Linux)",
             202: "KindleGen (macOS)"}
_CDE = {"EBOK": "gekauftes Kindle-Buch", "PDOC": "persönliches Dokument (z. B. per „Send to Kindle“)",
        "EBSP": "Leseprobe", "NWPR": "Zeitung", "MAGZ": "Zeitschrift"}
# EXTH-Typ → (Bezeichnung, Risiko, Kategorie, Art des Werts: s=Text, i=Zahl)
_EXTH: dict[int, tuple[str, str, str, str]] = {
    1: ("DRM-Server", RISK_INFO, CAT_LINK_ID, "s"), 2: ("DRM-Händler-Kennung", RISK_INFO, CAT_LINK_ID, "s"),
    3: ("DRM-Buchkennung", RISK_INFO, CAT_LINK_ID, "s"),
    100: ("Autor", RISK_WARN, CAT_PERSON, "s"), 101: ("Verlag", RISK_WARN, CAT_PERSON, "s"),
    102: ("Impressum", RISK_INFO, CAT_PERSON, "s"), 103: ("Beschreibung", RISK_INFO, CAT_TEXT, "s"),
    104: ("ISBN", "", "", "s"), 105: ("Schlagwort", "", "", "s"), 106: ("Veröffentlicht", RISK_INFO, CAT_TIME, "s"),
    107: ("Rezension", RISK_INFO, CAT_TEXT, "s"), 108: ("Mitwirkung", RISK_WARN, CAT_PERSON, "s"),
    109: ("Rechte", RISK_INFO, CAT_PERSON, "s"), 110: ("Themen-Code", "", "", "s"), 111: ("Art", "", "", "s"),
    112: ("Quelle", RISK_INFO, CAT_LINK_ID, "s"), 113: ("ASIN", RISK_INFO, CAT_LINK_ID, "s"),
    114: ("Versionsnummer", "", "", "s"), 115: ("Leseprobe", "", "", "i"), 116: ("Lesebeginn (Position)", "", "", "i"),
    117: ("Jugendschutz", "", "", "s"), 118: ("Preis", "", "", "s"), 119: ("Währung", "", "", "s"),
    121: ("KF8-Grenze (Datensatz)", "", "", "i"), 122: ("Festes Layout", "", "", "s"), 123: ("Buchtyp", "", "", "s"),
    124: ("Ausrichtung", "", "", "s"), 125: ("Anzahl Ressourcen", "", "", "i"), 126: ("Originalauflösung", "", "", "s"),
    129: ("KF8-Titelbild", "", "", "s"), 201: ("Titelbild (Bild Nr.)", "", "", "i"),
    202: ("Vorschaubild (Bild Nr.)", "", "", "i"), 203: ("Ersatz-Titelbild", "", "", "i"),
    204: ("Erstell-Programm", RISK_INFO, CAT_SOFTWARE, "i"), 205: ("Programm-Version (Haupt)", "", "", "i"),
    206: ("Programm-Version (Neben)", "", "", "i"), 207: ("Programm-Build", "", "", "i"),
    208: ("Wasserzeichen", RISK_WARN, CAT_HIDDEN, "s"), 209: ("Manipulationsschutz-Schlüssel", RISK_INFO, CAT_LINK_ID, "s"),
    300: ("Schrift-Signatur", "", "", "s"), 401: ("Kopiergrenze (%)", "", "", "i"), 402: ("Verlagsgrenze", "", "", "s"),
    404: ("Vorlesefunktion gesperrt", "", "", "i"), 405: ("Ausleihe", RISK_INFO, "", "i"),
    406: ("Leihfrist", RISK_INFO, CAT_TIME, "s"), 501: ("Kindle-Dokumenttyp", RISK_INFO, "", "s"),
    502: ("Zuletzt aktualisiert", RISK_INFO, CAT_TIME, "s"), 503: ("Titel (aktualisiert)", RISK_INFO, CAT_TEXT, "s"),
    504: ("ASIN", RISK_INFO, CAT_LINK_ID, "s"), 508: ("Titel (Aussprache)", "", "", "s"),
    517: ("Autor (Aussprache)", "", "", "s"), 524: ("Sprache", "", "", "s"), 525: ("Schreibrichtung", "", "", "s"),
    527: ("Blätterrichtung", "", "", "s"), 529: ("Quelle (Konvertierung)", RISK_INFO, CAT_SOFTWARE, "s"),
    534: ("Eingabeformat", RISK_INFO, CAT_SOFTWARE, "s"), 535: ("KindleGen-Build", RISK_INFO, CAT_SOFTWARE, "s"),
    536: ("HD-Bilder", "", "", "s"), 538: ("Auflösung", "", "", "s"), 542: ("Container-Kennung", RISK_INFO, CAT_LINK_ID, "s"),
    543: ("Container-Typ", "", "", "s"), 547: ("Im Speicher erzeugt", "", "", "s"),
}


def _palm_time(v: int) -> str:
    if v == 0:
        return "nicht gesetzt"
    if v & 0x80000000:  # vorzeichenlos ab 1904 (Palm-Konvention)
        d = dt.datetime(1904, 1, 1, tzinfo=dt.UTC) + dt.timedelta(seconds=v)
    else:  # vorzeichenbehaftet ab 1970 (Calibre, KindleGen)
        d = dt.datetime.fromtimestamp(v, dt.UTC)
    return d.strftime("%Y-%m-%d %H:%M:%S")


def _exth_value(kind: str, raw: bytes, enc: str) -> str:
    if kind == "i" and len(raw) in (1, 2, 4, 8):
        return str(int.from_bytes(raw, "big"))
    text = raw.decode(enc, "replace").rstrip("\x00")
    if text.isprintable():
        return text
    return raw[:64].hex(" ") + (" …" if len(raw) > 64 else "")


class MobiDetails:
    """Kindle/Mobipocket (MOBI, AZW, AZW3, PRC) und PalmDOC: PalmDB-, MOBI- und EXTH-Kopf."""

    name = "E-Book (MOBI)"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind in ("mobi", "pdb", "kfx")

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        b = f.data
        if f.kind.kind == "kfx":
            head = bytes(b[:8])
            fmt_ = "Topaz" if head[:3] == b"TPZ" else "KFX" + (" mit Kopierschutz (DRMION)" if head[:1] == b"\xea" else "")
            r.add(G_MOBI, "Format", fmt_)
            r.add(G_MOBI, "Hinweis", "neueres Kindle-Format, dessen Inhalt remmeta nicht auswertet (nur MOBI/AZW3)",
                  note="Käuferdaten stehen bei gekauften Büchern meist im Kopierschutz und sind ohne Schlüssel "
                       "nicht lesbar")
            if head[:1] == b"\xea" or head[:3] == b"TPZ":
                r.warnings.append("E-Book mit Kopierschutz: Inhalt verschlüsselt")
            return r
        if f.size < 86:
            r.add(G_MOBI, "Hinweis", "zu kurz")
            return r
        g = G_MOBI
        name = bytes(b[:32]).split(b"\x00")[0].decode("latin-1", "replace")
        attrs, ver, ctime, mtime, btime = struct.unpack(">HHIII", b[32:48])
        r.add(g, "Datenbank-Name (PalmDB)", name, key="pdb.name", risk=RISK_INFO, cat=CAT_TEXT,
              note="gekürzter Titel; bei Calibre/KindleGen aus dem Buchtitel")
        r.add(g, "Erstellt (PalmDB)", _palm_time(ctime), key="pdb.ctime", risk=RISK_INFO, cat=CAT_TIME,
              note="Zeit beim Erzeugen der Datei, UTC")
        r.add(g, "Geändert (PalmDB)", _palm_time(mtime), key="pdb.mtime", risk=RISK_INFO, cat=CAT_TIME)
        if btime:
            r.add(g, "Gesichert (PalmDB)", _palm_time(btime), key="pdb.btime", risk=RISK_INFO, cat=CAT_TIME)
        typ, creator = bytes(b[60:64]).decode("latin-1"), bytes(b[64:68]).decode("latin-1")
        r.add(g, "Typ/Ersteller (PalmDB)", f"{typ}/{creator}")
        nrec = struct.unpack(">H", b[76:78])[0]
        r.add(g, "Datensätze", nrec)
        if nrec == 0 or 78 + 8 * nrec > f.size:
            return r
        rec0 = struct.unpack(">I", b[78:82])[0]
        if rec0 + 16 > f.size:
            return r
        comp, _, text_len, _, _, enc_type = struct.unpack(">HHIHHH", b[rec0:rec0 + 14])
        r.add(g, "Kompression", {1: "keine", 2: "PalmDOC", 17480: "HUFF/CDIC"}.get(comp, str(comp)))
        r.add(g, "Textlänge", fmt.size(text_len))
        if enc_type:
            r.add(g, "Kopierschutz (DRM)", {1: "Mobipocket (alt)", 2: "Mobipocket/Kindle"}.get(enc_type, str(enc_type)),
                  risk=RISK_INFO, note="Text nur auf dem Gerät des Käufers lesbar")
            r.warnings.append("E-Book mit Kopierschutz: Text verschlüsselt, nur Kopfdaten auswertbar")
        if f.kind.kind == "pdb" or bytes(b[rec0 + 16:rec0 + 20]) != b"MOBI":
            return r
        m = rec0 + 16
        if m + 24 > f.size:
            r.add(g, "Hinweis", "MOBI-Kopf endet vorzeitig – abgeschnitten?")
            return r
        hlen, mtype, code, uid, fver = struct.unpack(">IIIII", b[m + 4:m + 24])
        if m + hlen > f.size:
            r.add(g, "Hinweis", "MOBI-Kopf reicht über das Dateiende – abgeschnitten?")
            hlen = min(hlen, f.size - m)
        enc = "cp1252" if code == 1252 else "utf-8"
        r.add(g, "MOBI-Typ", _MOBI_TYPES.get(mtype, str(mtype)))
        r.add(g, "Kodierung", _ENCODINGS.get(code, str(code)))
        r.add(g, "Formatversion", f"{fver}" + (" (KF8/AZW3)" if fver >= 8 else ""))
        r.add(g, "Eindeutige Nummer", uid, key="mobi.uid", risk=RISK_INFO, cat=CAT_LINK_ID)
        if hlen >= 0x50:
            name_off, name_len, loc = struct.unpack(">III", b[rec0 + 84:rec0 + 96])
            if 0 < name_len < 4096 and rec0 + name_off + name_len <= f.size:
                r.add(g, "Titel", bytes(b[rec0 + name_off:rec0 + name_off + name_len]).decode(enc, "replace"),
                      key="mobi.fullname", risk=RISK_INFO, cat=CAT_TEXT)
            if loc:
                r.add(g, "Gebietsschema", f"0x{loc:X}")
        exth_flag = struct.unpack(">I", b[rec0 + 128:rec0 + 132])[0] if hlen >= 0x74 else 0
        if hlen >= 0xA0:
            drm_off, drm_cnt = struct.unpack(">II", b[rec0 + 168:rec0 + 176])
            if drm_off != 0xFFFFFFFF and drm_cnt:
                r.add(g, "DRM-Schlüssel", f"{drm_cnt}", risk=RISK_INFO)
        e = m + hlen
        if not (exth_flag & 0x40) or bytes(b[e:e + 4]) != b"EXTH" or e + 12 > f.size:
            if exth_flag & 0x40 and e + 12 > f.size:
                r.add(g, "Hinweis", "EXTH-Kopf fehlt (Datei endet vorzeitig – abgeschnitten?)")
            return r
        _, count = struct.unpack(">II", b[e + 4:e + 12])
        pos = e + 12
        ver_parts: dict[int, str] = {}
        per_type: Counter[int] = Counter()  # gleiche Typen (z. B. hunderte Schlagwörter) nur bis MAX_EXTH_SAME zeigen
        read = 0
        for _ in range(min(count, 5000)):
            if pos + 8 > f.size:
                break
            et, el = struct.unpack(">II", b[pos:pos + 8])
            if el < 8 or pos + el > f.size:
                break
            raw = bytes(b[pos + 8:pos + el])
            pos += el
            read += 1
            per_type[et] += 1
            if per_type[et] > MAX_EXTH_SAME:
                continue
            label, risk, cat, kind = _EXTH.get(et, (f"EXTH {et}", "", "", "s"))
            val = _exth_value(kind, raw, enc)
            if et in (205, 206, 207):
                ver_parts[et] = val
                continue
            note = ""
            if et == 204:
                val = _CREATORS.get(int(val), val) if val.isdigit() else val
            elif et == 501:
                note = _CDE.get(val.strip(), "")
                if val.strip() == "PDOC":
                    risk = RISK_WARN
            elif et == 108 and re.search(r"calibre|kindlegen|https?://", val, re.I):
                risk, cat = RISK_INFO, CAT_SOFTWARE
            elif et == 112 and val.lower().startswith("calibre:"):
                label, note = "Calibre-Buchkennung", "Kennung des Buchs in der Calibre-Bibliothek, aus der es stammt"
            elif et == 208:
                note = "Kennung, die Amazon beim Kauf einträgt; verbindet die Datei mit dem Käuferkonto"
            elif et == 115 and val == "1":
                val = "ja"
            group = g if et in _EXTH else G_EXTH
            if et == 103:
                val = " ".join(re.sub(r"<[^>]+>", " ", val).split())[:1200]
            r.add(group, label, val[:1500], key=f"EXTH:{et}", risk=risk, cat=cat, note=note)
        if ver_parts:
            r.add(g, "Programm-Version", ".".join(ver_parts.get(k, "?") for k in (205, 206, 207)), key="EXTH:205-207",
                  risk=RISK_INFO, cat=CAT_SOFTWARE)
        for et, n in sorted(per_type.items()):
            if n > MAX_EXTH_SAME:
                label = _EXTH.get(et, (f"EXTH {et}",))[0]
                r.add(G_EXTH if et not in _EXTH else g, f"{label}: weitere", f"{n - MAX_EXTH_SAME} nicht angezeigt")
        if read < count:
            r.add(g, "Hinweis", f"EXTH-Kopf nennt {count} Einträge, lesbar sind {read}"
                  + (" (beschädigt oder abgeschnitten?)" if read < min(count, 5000) else " (Rest nicht gelesen)"))
        return r
