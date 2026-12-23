"""Schriften: TrueType/OpenType (.ttf/.otf/.ttc) und Web-Schriften (.woff/.woff2), gelesen mit fontTools.

Eine Schrift verrät über ihre Namenstabelle, wer sie entworfen, hergestellt und lizenziert hat, über `head`
(und FontForges `FFTM`) **wann** sie erstellt und zuletzt geändert wurde und über Versions-/ID-Texte und
Zusatztabellen, **mit welchem Programm** (FontForge, Glyphs, FontLab, ttfautohint, VTT …). Bei selbst gebauten
Schriften steht dort oft der eigene Name oder (FontForge: „Created by <Benutzer> with FontForge“) der
Benutzername des Rechners. WOFF-Dateien können zusätzlich XML-Metadaten mit **Lizenznehmer** tragen.
"""

from __future__ import annotations

import datetime as dt
import locale
import logging
import re
import struct
import warnings
import zlib
from typing import Any

from .. import fmt
from ..base import Context, FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from ..sensitive import CAT_LINK_ID, CAT_PERSON, CAT_SOFTWARE, CAT_TEXT, CAT_TIME
from .docutil import attr, cert_names, local, parse_xml, text_of

G_FONT = "Schrift"
G_NAMES = "Schrift: Namenstabelle"
G_WOFF = "Schrift: WOFF-Metadaten"
FONT_KINDS = {"ttf", "otf", "woff", "woff2"}
MAX_FONTS = 8  # Schriften je Sammlung (.ttc), die ganz ausgewertet werden
MAX_MORE = 120  # danach nur mit Namen

_EPOCH_1904 = dt.datetime(1904, 1, 1, tzinfo=dt.UTC)

# Name-ID → (Bezeichnung, Risiko, Kategorie); Übersetzungen nur bei Namen mit Personenbezug zeigen
_NAME_IDS: dict[int, tuple[str, str, str]] = {
    0: ("Copyright", RISK_WARN, CAT_PERSON), 1: ("Familie", "", ""), 2: ("Stil", "", ""),
    3: ("Eindeutige Kennung", RISK_INFO, CAT_SOFTWARE), 4: ("Vollständiger Name", "", ""),
    5: ("Version", RISK_INFO, CAT_SOFTWARE), 6: ("PostScript-Name", "", ""),
    7: ("Marke", RISK_WARN, CAT_PERSON), 8: ("Hersteller", RISK_WARN, CAT_PERSON),
    9: ("Gestaltung (Designer)", RISK_WARN, CAT_PERSON), 10: ("Beschreibung", RISK_INFO, CAT_TEXT),
    11: ("Internetseite des Herstellers", RISK_INFO, CAT_PERSON),
    12: ("Internetseite des Designers", RISK_WARN, CAT_PERSON), 13: ("Lizenz", "", ""),
    14: ("Lizenz-Adresse", "", ""), 16: ("Typografische Familie", "", ""), 17: ("Typografischer Stil", "", ""),
    18: ("Name für Mac", "", ""), 19: ("Beispieltext", RISK_INFO, CAT_TEXT),
    20: ("PostScript-CID-Name", "", ""), 21: ("WWS-Familie", "", ""), 22: ("WWS-Stil", "", ""),
    23: ("Hintergrund-Palette hell", "", ""), 24: ("Hintergrund-Palette dunkel", "", ""),
    25: ("Präfix für Variationen", "", ""),
}
_PERSONAL_IDS = {0, 7, 8, 9, 10, 11, 12, 19}

# OS/2-Hersteller-Kennungen (Auswahl; vollständige Liste bei Microsoft „Registered vendor IDs“)
_VENDORS = {
    "ADBE": "Adobe", "MS": "Microsoft", "MSFT": "Microsoft", "GOOG": "Google", "APPL": "Apple", "MONO": "Monotype",
    "LINO": "Linotype", "B&H": "Bigelow & Holmes", "BITS": "Bitstream", "FBI": "The Font Bureau", "URW": "URW",
    "ITC": "ITC", "TMC": "Monotype", "HL": "High-Logic (FontCreator)", "PfEd": "FontForge (Standardwert)",
    "UKWN": "unbekannt (Standardwert mancher Programme)", "NONE": "keine Angabe", "PYRS": "FontLab (Standardwert)",
    "GLYF": "Glyphs (Standardwert)", "ALTS": "Altsys/Fontographer", "AMZN": "Amazon", "CTDL": "China Type Design",
    "DAMA": "Dalton Maag", "ESIG": "E-Signature", "FSI": "FontShop", "H&FJ": "Hoefler&Co", "TYPO": "Typotheque",
    "NOKO": "Noto (Google)", "IBM": "IBM", "SAMS": "Samsung", "HP": "HP", "SUN": "Sun", "1ASC": "Ascender",
}
_FSTYPE = {0x2: "nur mit Lizenz (Einbetten verboten)", 0x4: "Vorschau und Druck", 0x8: "bearbeitbar"}
_TABLE_TOOLS = {
    "FFTM": "FontForge (Zeitstempel-Tabelle)", "PfEd": "FontForge (Zusatztabelle, kann Kommentare enthalten)",
    "TTFA": "ttfautohint (Aufrufoptionen)", "TSI0": "Microsoft VTT (Hinting-Quelltext enthalten)",
    "TSIV": "Microsoft VOLT (Quelltext enthalten)", "TSIP": "Microsoft VOLT (Projektdaten)",
    "TSIJ": "Microsoft VOLT", "TSIB": "Microsoft VTT", "TSID": "Microsoft VTT",
    "LTSH": "", "Zapf": "Apple (Zapf-Tabelle)", "prop": "Apple (AAT)", "morx": "Apple (AAT)", "mort": "Apple (AAT)",
    "Debg": "Debug-Daten (Glyphs/fontmake)", "BDF ": "FontForge (BDF-Eigenschaften)",
}
_TOOL_TEXT = [  # (Muster in Name-ID 3/5/0/10, Programm)
    (re.compile(r"FontForge\s*([\d.]+)?", re.I), "FontForge"), (re.compile(r"ttfautohint\s*\(v?([\d.]+)", re.I), "ttfautohint"),
    (re.compile(r"Glyphs\s*([\d.]+)?", re.I), "Glyphs"), (re.compile(r"FontLab\s*(?:Studio|VI|7|8)?\s*([\d.]+)?", re.I), "FontLab"),
    (re.compile(r"Fontographer\s*([\d.]+)?", re.I), "Fontographer"), (re.compile(r"FontCreator\s*([\d.]+)?", re.I), "FontCreator"),
    (re.compile(r"makeotf(?:\.lib)?([\d.]+)?", re.I), "Adobe makeotf (AFDKO)"), (re.compile(r"hotconv\s*([\d.]+)?", re.I), "Adobe hotconv (AFDKO)"),
    (re.compile(r"fontmake\s*([\d.]+)?", re.I), "fontmake"), (re.compile(r"gftools\s*([\d.]+)?", re.I), "gftools"),
    (re.compile(r"Birdfont\s*([\d.]+)?", re.I), "BirdFont"), (re.compile(r"Calligraphr", re.I), "Calligraphr"),
    (re.compile(r"FontStruct", re.I), "FontStruct"), (re.compile(r"Fontself", re.I), "Fontself"),
    (re.compile(r"IcoMoon", re.I), "IcoMoon"), (re.compile(r"Fontello", re.I), "Fontello"),
    (re.compile(r"fontawesome", re.I), "Font Awesome"), (re.compile(r"Transfonter", re.I), "Transfonter"),
    (re.compile(r"Font Squirrel", re.I), "Font Squirrel Generator"), (re.compile(r"svg2ttf", re.I), "svg2ttf"),
    (re.compile(r"\bpyftsubset|fontTools", re.I), "fontTools"),
]
_FONTFORGE_USER = re.compile(r"Created by (.+?) with FontForge", re.I)
_FONTFORGE_ID = re.compile(r"FontForge\s*[\d.]*\s*:\s*(.+?)\s*:\s*(\d{1,2})-(\d{1,2})-(\d{4})")
_SUBSET = re.compile(r"^[A-Z]{6}\+")


def _t1904(sec: int) -> str:
    if not sec or sec < 0:
        return "nicht gesetzt (0)"
    try:
        d = _EPOCH_1904 + dt.timedelta(seconds=sec)
    except OverflowError:
        return f"ungültig ({sec})"
    text = d.strftime("%Y-%m-%d %H:%M:%S")
    if d.year < 1985:
        text += " (offensichtlich nicht gesetzt)"
    return text


def _lang(name) -> str:
    if name.platformID == 3:
        code = locale.windows_locale.get(name.langID)
        return code.replace("_", "-") if code else f"0x{name.langID:04X}"
    if name.platformID == 1:
        from fontTools.ttLib.tables._n_a_m_e import _MAC_LANGUAGES
        return "Mac" + ("" if name.langID == 0 else f" {_MAC_LANGUAGES.get(name.langID, name.langID)}")
    return f"Plattform {name.platformID}"


def _is_english(name) -> bool:
    return (name.platformID == 3 and name.langID == 0x409) or (name.platformID == 1 and name.langID == 0) \
        or name.platformID == 0


def _name_text(name) -> str:
    try:
        return name.toUnicode().replace("\x00", "").strip()
    except (UnicodeDecodeError, ValueError):
        return name.string.decode("latin-1", "replace") if isinstance(name.string, bytes) else str(name.string)


def _names(font) -> dict[int, list[tuple[str, str]]]:
    """Name-ID → [(Sprache, Text)], englischer Wert zuerst, gleiche Texte nur einmal."""
    out: dict[int, list[tuple[str, str]]] = {}
    if "name" not in font:
        return out
    recs = sorted(font["name"].names, key=lambda n: (n.nameID, not _is_english(n), n.platformID, n.langID))
    for n in recs:
        text = _name_text(n)
        if not text:
            continue
        lst = out.setdefault(n.nameID, [])
        if all(t != text for _, t in lst):
            lst.append((_lang(n), text))
    return out


def _tools(texts: list[str], tables: list[str]) -> list[str]:
    found: list[str] = []
    for text in texts:
        for pat, label in _TOOL_TEXT:
            m = pat.search(text)
            if m:
                ver = m.group(1) if m.groups() and m.group(1) else ""
                item = f"{label} {ver}".strip()
                if not any(x.startswith(label) for x in found):
                    found.append(item)
    for tag in tables:
        label = _TABLE_TOOLS.get(tag)
        if label:
            prog = label.split(" (")[0]
            if not any(x.startswith(prog) for x in found):
                found.append(prog)
    return found


def _fftm(raw: bytes) -> list[tuple[str, str]]:
    """FontForge-Zeitstempel: Version, FontForge-Build, Erstellt, Geändert (je 64 Bit seit 1904)."""
    if len(raw) < 28:
        return []
    _, build, created, modified = struct.unpack(">Iqqq", raw[:28])
    return [("FontForge-Programmstand", _t1904(build)), ("Erstellt (FontForge)", _t1904(created)),
            ("Zuletzt geändert (FontForge)", _t1904(modified))]


def _woff_meta(r: AnalyzerResult, xml: bytes) -> None:
    root = parse_xml(xml)
    if root is None:
        r.add(G_WOFF, "Metadaten", f"{fmt.size(len(xml))}, nicht lesbar")
        return
    for el in root.iter():
        tag = local(el.tag)
        if tag == "uniqueid" and attr(el, "id"):
            r.add(G_WOFF, "Kennung", attr(el, "id"), risk=RISK_INFO, cat=CAT_LINK_ID)
        elif tag == "vendor":
            val = ", ".join(x for x in (attr(el, "name"), attr(el, "url")) if x)
            if val:
                r.add(G_WOFF, "Hersteller", val, risk=RISK_WARN, cat=CAT_PERSON)
        elif tag == "credit":
            val = ", ".join(x for x in (attr(el, "name"), attr(el, "role"), attr(el, "url")) if x)
            if val:
                r.add(G_WOFF, "Mitwirkende", val, risk=RISK_WARN, cat=CAT_PERSON)
        elif tag == "licensee" and attr(el, "name"):
            r.add(G_WOFF, "Lizenznehmer", attr(el, "name"), risk=RISK_WARN, cat=CAT_PERSON,
                  note="Käufer der Schriftlizenz, z. B. die Firma hinter einer Webseite")
        elif tag in ("description", "copyright", "trademark", "license"):
            label = {"description": "Beschreibung", "copyright": "Copyright", "trademark": "Marke",
                     "license": "Lizenz"}[tag]
            text = text_of(el, 600)
            if tag == "license" and attr(el, "url"):
                text = f"{text} ({attr(el, 'url')})".strip()
            if text:
                r.add(G_WOFF, label, text, risk=RISK_WARN if tag == "copyright" else "",
                      cat=CAT_PERSON if tag == "copyright" else "")
        elif tag == "extension":
            r.add(G_WOFF, "Erweiterung", text_of(el, 400), risk=RISK_INFO, cat=CAT_TEXT)


def _one_font(r: AnalyzerResult, font, prefix: str) -> list[str]:
    """Eine Schrift auswerten; gibt Programm-Hinweise zurück."""
    tables = sorted(t for t in font.reader.keys() if t != "GlyphOrder")
    broken: list[str] = []  # Tabellen, deren Angaben fehlen (fontTools wirft bei Schäden beliebige Ausnahmen)
    g = G_FONT + (f" {prefix}" if prefix else "")
    try:
        names = _names(font)
    except Exception as e:  # noqa: BLE001 – defekte Namenstabelle: Rest trotzdem zeigen
        r.add(g, "Hinweis", f"Namenstabelle nicht lesbar: {e}"[:300])
        names = {}
    first = {nid: vals[0][1] for nid, vals in names.items()}
    full = first.get(4) or first.get(1) or "?"
    r.add(g, "Name", full + (f" ({first[2]})" if 2 in first and first[2] not in full else ""))
    ps = first.get(6, "")
    if _SUBSET.match(ps):
        r.add(g, "Teilmenge", f"ja ({ps[:7]} vor dem Namen)", risk=RISK_INFO,
              note="nur die benutzten Zeichen; so betten PDF-Programme Schriften ein")

    # Namenstabelle
    gn = G_NAMES + (f" {prefix}" if prefix else "")
    translations = 0
    for nid, vals in names.items():
        label, risk, cat = _NAME_IDS.get(nid, (f"Name-ID {nid}", RISK_INFO if nid >= 256 else "", ""))
        shown = vals if nid in _PERSONAL_IDS else vals[:1]
        translations += len(vals) - len(shown)
        for i, (lang, text) in enumerate(shown):
            name = label if i == 0 else f"{label} ({lang})"
            note = "eigener Eintrag des Programms (ID ab 256, z. B. Namen von Varianten)" if nid >= 256 and i == 0 else ""
            r.add(gn, name, text[:1500], key=f"name:{nid}", risk=risk, cat=cat, note=note)
    if translations:
        r.add(gn, "Übersetzte Namen", f"{translations} weitere Einträge in anderen Sprachen (Familie, Stil …)")
    for text in (first.get(0, ""), first.get(10, "")):
        m = _FONTFORGE_USER.search(text)
        user = m.group(1).strip(" ,") if m else ""  # Linux: voller Name aus GECOS, oft „,,,“ oder „Name,,,“
        if user:
            r.add(gn, "Benutzername (FontForge)", user, risk=RISK_WARN, cat=CAT_PERSON,
                  note="FontForge trägt als Copyright den Benutzernamen (bzw. vollen Namen) des Rechners ein")
    m = _FONTFORGE_ID.search(first.get(3, ""))
    if m:
        r.add(g, "Erstellt (laut Kennung)", f"{m.group(4)}-{int(m.group(3)):02d}-{int(m.group(2)):02d}",
              risk=RISK_INFO, cat=CAT_TIME, note="FontForge schreibt das Erstelldatum in die eindeutige Kennung")

    # Zeiten und Technik
    if "head" in tables:
        try:  # roh lesen: fontTools deutet zu kleine Werte stillschweigend als Unix-Zeit um
            created, modified = struct.unpack(">qq", bytes(font.reader["head"][20:36]))
            r.add(g, "Erstellt", _t1904(created), key="head.created", risk=RISK_INFO, cat=CAT_TIME,
                  note="Zeit des Rechners beim Erzeugen, ohne Zeitzone")
            r.add(g, "Zuletzt geändert", _t1904(modified), key="head.modified", risk=RISK_INFO, cat=CAT_TIME)
            head = font["head"]
            r.add(g, "Schriftversion (head)", f"{head.fontRevision:.3f}")
            r.add(g, "Einheiten pro Geviert", head.unitsPerEm)
        except Exception as e:  # noqa: BLE001 – defekte head-Tabelle
            r.add(g, "Hinweis", f"head-Tabelle nicht lesbar: {e}"[:300])
    if "FFTM" in tables:
        try:
            for label, val in _fftm(font.reader["FFTM"]):
                r.add(g, label, val, key="FFTM", risk=RISK_INFO, cat=CAT_TIME)
        except (struct.error, KeyError):
            broken.append("FFTM")
    outline = "TrueType (glyf)" if "glyf" in tables else "PostScript (CFF2)" if "CFF2" in tables else \
        "PostScript (CFF)" if "CFF " in tables else "nur Bitmaps/Farbbilder" if {"CBDT", "sbix", "EBDT"} & set(tables) \
        else "unbekannt"
    r.add(g, "Umrisse", outline)
    if "maxp" in tables:
        try:
            r.add(g, "Glyphen", fmt.num(font["maxp"].numGlyphs))
        except Exception:  # noqa: BLE001
            broken.append("maxp")
    if "cmap" in tables:
        try:
            cmap = font.getBestCmap() or {}
            if cmap:
                r.add(g, "Zeichen (Unicode)", fmt.num(len(cmap)))
        except Exception:  # noqa: BLE001
            broken.append("cmap")
    if "OS/2" in tables:
        try:
            os2 = font["OS/2"]
            vid = str(os2.achVendID).strip("\x00 ")
            if vid:
                r.add(g, "Hersteller-Kennung (OS/2)", vid + (f" – {_VENDORS[vid]}" if vid in _VENDORS else ""),
                      key="OS/2.achVendID", risk=RISK_INFO, cat=CAT_SOFTWARE if vid in ("PfEd", "PYRS", "GLYF", "HL") else "",
                      note="vierstellige, bei Microsoft registrierte Kennung des Herstellers")
            fs = os2.fsType
            perm = "installierbar (keine Einschränkung)" if fs & 0xE == 0 else \
                ", ".join(v for k, v in _FSTYPE.items() if fs & k) or f"0x{fs:04X}"
            if fs & 0x100:
                perm += ", keine Teilmengen"
            if fs & 0x200:
                perm += ", nur Bitmaps einbetten"
            r.add(g, "Einbetten erlaubt", perm, key="OS/2.fsType")
            r.add(g, "Strichstärke", os2.usWeightClass)
        except Exception:  # noqa: BLE001
            broken.append("OS/2")
    if "fvar" in tables:
        try:
            axes = [f"{a.axisTag} {a.minValue:g}–{a.maxValue:g}" for a in font["fvar"].axes]
            r.add(g, "Variable Schrift", ", ".join(axes))
        except Exception:  # noqa: BLE001
            broken.append("fvar")
    color = [n for t, n in (("COLR", "COLR"), ("SVG ", "SVG"), ("sbix", "sbix (Apple)"), ("CBDT", "CBDT (Google)"))
             if t in tables]
    if color:
        r.add(g, "Farbglyphen", ", ".join(color))
    feats = set()
    for t in ("GSUB", "GPOS"):
        if t in tables:
            try:
                fl = font[t].table.FeatureList
                feats |= {fr.FeatureTag for fr in (fl.FeatureRecord if fl else [])}
            except Exception:  # noqa: BLE001
                broken.append(t)
    if feats:
        r.add(g, "OpenType-Funktionen", ", ".join(sorted(feats)[:40]))
    hinting = []
    if "fpgm" in tables or "prep" in tables:
        hinting.append("TrueType-Hinting")
    if "TTFA" in tables:
        hinting.append("ttfautohint")
    if any(t.startswith("TSI") for t in tables):
        hinting.append("Microsoft VTT/VOLT (Quelltext steckt noch in der Datei)")
    if hinting:
        r.add(g, "Hinting", ", ".join(hinting))
    if "TTFA" in tables:
        try:
            opts = bytes(font.reader["TTFA"]).decode("ascii", "replace").strip()
            r.add(g, "ttfautohint-Optionen", opts[:600], key="TTFA", risk=RISK_INFO, cat=CAT_SOFTWARE)
        except KeyError:
            pass
    if "CFF " in tables:
        try:
            top = font["CFF "].cff.topDictIndex[0]
            for k, label in (("Notice", "CFF-Hinweis"), ("Copyright", "CFF-Copyright"), ("FullName", "CFF-Name"),
                             ("version", "CFF-Version")):
                v = getattr(top, k, None)
                if v and str(v) not in first.values():
                    r.add(g, label, str(v)[:600], risk=RISK_WARN if k in ("Notice", "Copyright") else "",
                          cat=CAT_PERSON if k in ("Notice", "Copyright") else "")
        except Exception:  # noqa: BLE001
            broken.append("CFF")
    if "DSIG" in tables:
        raw = bytes(font.reader["DSIG"])
        signers = cert_names(raw)
        r.add(g, "Digitale Signatur", "; ".join(signers) if signers else
              ("leer (Platzhalter)" if len(raw) <= 8 else f"{fmt.size(len(raw))}, ohne lesbare Namen"),
              key="DSIG", risk=RISK_INFO if signers else "", cat=CAT_PERSON if signers else "",
              note="Namen aus den Zertifikaten der Signatur (nicht geprüft)" if signers else "")
    if "meta" in tables:
        try:
            md = font["meta"].data
            for k, v in md.items():
                r.add(g, f"meta: {k}", (v if isinstance(v, str) else v.decode("utf-8", "replace"))[:400])
        except Exception:  # noqa: BLE001
            broken.append("meta")
    r.unread(g, broken)
    extra = [t for t in tables if t in _TABLE_TOOLS and _TABLE_TOOLS[t]]
    if extra:
        r.add(g, "Zusatztabellen von Programmen", ", ".join(f"{t.strip()} ({_TABLE_TOOLS[t]})" for t in extra),
              risk=RISK_INFO, cat=CAT_SOFTWARE)
    r.add(g, "Tabellen", ", ".join(t.strip() for t in tables))
    texts = [first.get(i, "") for i in (3, 5, 0, 10, 8)]
    if "CFF " in tables and "CFF" not in broken:
        texts.append(str(getattr(getattr(font["CFF "], "cff", None), "fontNames", "")))
    return _tools(texts, tables)


def _more_fonts(r: AnalyzerResult, fonts: list[Any]) -> None:
    """Schriften einer Sammlung jenseits von MAX_FONTS nur mit Namen; Personenangaben, die neu sind, gelb."""
    seen: set[str] = set()
    for font in fonts[:MAX_FONTS]:
        try:
            seen |= {t for nid, vals in _names(font).items() if nid in _PERSONAL_IDS for _, t in vals}
        except Exception:  # noqa: BLE001 – bei der Schrift selbst schon gemeldet (_one_font)
            pass
    shown = fonts[MAX_FONTS:MAX_FONTS + MAX_MORE]
    for i, font in enumerate(shown, MAX_FONTS + 1):
        try:
            names = _names(font)
        except Exception:  # noqa: BLE001
            r.add(G_FONT, f"Schrift {i}", "Namenstabelle nicht lesbar")
            continue
        full = (names.get(4) or names.get(1) or [("", "?")])[0][1]
        new = [t for nid in (0, 7, 8, 9, 12) for _, t in names.get(nid, [])[:1] if t not in seen]
        seen.update(new)
        r.add(G_FONT, f"Schrift {i}", "; ".join([full] + new)[:600], risk=RISK_WARN if new else "",
              cat=CAT_PERSON if new else "",
              note="nur Name (und Copyright/Hersteller/Designer, falls anders als bei den Schriften davor)")
    if len(fonts) > MAX_FONTS + MAX_MORE:
        r.add(G_FONT, "…", f"weitere {len(fonts) - MAX_FONTS - MAX_MORE} Schriften der Sammlung nicht aufgeführt")


class FontDetails:
    """Schriften: Namenstabelle, Zeiten, Hersteller, Erstell-Programm, Einbett-Rechte, WOFF-Metadaten."""

    name = "Schrift"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind in FONT_KINDS

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        from fontTools.ttLib import TTCollection, TTFont, TTLibError

        logging.getLogger("fontTools").setLevel(logging.ERROR)  # Hinweise zu defekten Tabellen nicht auf die Konsole
        r = AnalyzerResult()
        fonts: list[Any] = []
        coll = None
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                if bytes(f.data[:4]) == b"ttcf":
                    coll = TTCollection(str(f.path), lazy=True)
                    fonts = list(coll.fonts)
                else:
                    fonts = [TTFont(str(f.path), lazy=True)]
        except (TTLibError, OSError, struct.error, ValueError, AssertionError, zlib.error, Exception) as e:  # noqa: BLE001 – fontTools wirft vieles
            r.add(G_FONT, "Hinweis", f"nicht lesbar: {e}"[:300])
            return r
        try:
            first = fonts[0]
            fmt_label = {"woff": "WOFF 1", "woff2": "WOFF 2"}.get(first.flavor or "", "")
            if coll is not None:
                r.add(G_FONT, "Schriftsammlung (TTC)", f"{len(fonts)} Schriften")
            if fmt_label:
                fd = first.flavorData
                ver = f"{fd.majorVersion}.{fd.minorVersion}" if fd and (fd.majorVersion or fd.minorVersion) else ""
                r.add(G_FONT, "Web-Schrift", fmt_label + (f", Schriftversion laut WOFF-Kopf {ver}" if ver else ""))
            tools: list[str] = []
            for i, font in enumerate(fonts[:MAX_FONTS]):
                prefix = f"{i + 1}" if len(fonts) > 1 else ""
                try:
                    for t in _one_font(r, font, prefix):
                        if t not in tools:
                            tools.append(t)
                except Exception as e:  # noqa: BLE001 – eine defekte Schrift soll die anderen nicht verhindern
                    r.add(G_FONT + (f" {prefix}" if prefix else ""), "Hinweis", f"teilweise nicht lesbar: {e}"[:300])
            if len(fonts) > MAX_FONTS:
                _more_fonts(r, fonts)
            for t in tools:
                r.add(G_FONT, "Erstellt mit (Vermutung)", t, risk=RISK_INFO, cat=CAT_SOFTWARE,
                      note="aus Versions-/Kennungstexten und Zusatztabellen")
            fd = first.flavorData if fmt_label else None
            if fd is not None:
                if fd.metaData:
                    _woff_meta(r, fd.metaData)
                if fd.privData:
                    pd = fd.privData
                    text = bytes(pd[:400]).decode("utf-8", "replace")
                    r.add(G_WOFF, "Private Daten", f"{fmt.size(len(pd))}: {text}" if text.isprintable() else
                          fmt.size(len(pd)), risk=RISK_INFO, cat=CAT_TEXT,
                          note="beliebige Daten des Herstellers, von Browsern ignoriert")
        finally:
            for font in fonts:
                try:
                    font.close()
                except (OSError, ValueError, AttributeError):  # nur Aufräumen: alles Gelesene steht im Bericht
                    pass
        return r
