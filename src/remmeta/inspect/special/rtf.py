"""RTF: Erzeugerprogramm, Autoren von Änderungen und Kommentaren, gelöschter und versteckter Text, rsids,
Vorlagenpfad, Pfade in Feldern, eigene Eigenschaften, eingebettete Objekte (OLE, Pakete mit Original-Pfad) und
Bilder (→ rekursiv).

Den {\\info}-Block (Titel, Autor, „zuletzt gespeichert von“, Firma, Zeiten) zeigt ExifTool.
"""

from __future__ import annotations

import re
import struct

from .. import fmt
from ...core.detect import detect_bytes
from ..base import Context, FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from ..sensitive import CAT_HIDDEN, CAT_PERSON, CAT_SOFTWARE, CAT_TEXT
from .docutil import add_child, add_path, find_paths
from .ole import G_PKG, parse_ole10native
from .ooxml import G_COMM, G_DOC, G_LINK, G_REV, MAX_ITEMS, MAX_SHOW_TEXT

MAX_RTF = 256 * 1024 * 1024
MAX_OBJECTS = 100
_SPECIAL = re.compile(r"[\\{}]")
_BIN = re.compile(r"\\bin(\d+) ?")
_TOKEN = re.compile(r"\\'([0-9a-fA-F]{2})|\\u(-?\d+) ?|\\([a-zA-Z]+)(-?\d+)? ?|\\([^a-zA-Z])|([{}])|([^\\{}\r\n]+)|[\r\n]+")
_LCID = {1031: "Deutsch (Deutschland)", 2055: "Deutsch (Schweiz)", 3079: "Deutsch (Österreich)",
         1033: "Englisch (USA)", 2057: "Englisch (Großbritannien)", 1036: "Französisch", 1040: "Italienisch",
         3082: "Spanisch", 1043: "Niederländisch", 1045: "Polnisch", 1049: "Russisch", 1055: "Türkisch",
         2052: "Chinesisch (vereinfacht)", 1041: "Japanisch", 1042: "Koreanisch", 1025: "Arabisch"}
_PICT_EXT = {"jpegblip": "jpg", "pngblip": "png", "emfblip": "emf", "wmetafile": "wmf", "macpict": "pict",
             "dibitmap": "bmp"}


def group_end(text: str, start: int) -> int:
    """Position nach der schließenden Klammer der Gruppe, die bei ``start`` („{“) beginnt."""
    depth = 0
    pos = start
    n = len(text)
    while pos < n:
        m = _SPECIAL.search(text, pos)
        if not m:
            return n
        i = m.start()
        c = text[i]
        if c == "\\":
            b = _BIN.match(text, i)
            pos = b.end() + int(b.group(1)) if b else i + 2
            continue
        depth += 1 if c == "{" else -1
        pos = i + 1
        if depth == 0:
            return pos
    return n


def groups(text: str, word: str, limit: int = 1000) -> list[str]:
    """Alle Gruppen „{\\word …}“ bzw. „{\\*\\word …}“."""
    out = []
    for m in re.finditer(r"\{(?:\\\*)?\\" + word + r"(?![a-zA-Z])", text):
        out.append(text[m.start():group_end(text, m.start())])
        if len(out) >= limit:
            break
    return out


def plain(rtf: str, codepage: str = "cp1252", skip_destinations: bool = True) -> str:
    """Sichtbarer Text einer RTF-Gruppe (Steuerwörter entfernt, \\'hh und \\uN dekodiert)."""
    out: list[str] = []
    pending = bytearray()
    skip_depth = 0
    depth = 0
    uc_skip = 0

    def flush() -> None:
        if pending:
            out.append(pending.decode(codepage, "replace"))
            pending.clear()

    tokens = list(_TOKEN.finditer(rtf))
    for i, m in enumerate(tokens):
        hexb, uni, word, _param, sym, brace, text = m.groups()
        if brace:
            flush()
            depth += 1 if brace == "{" else -1
            if skip_depth and depth < skip_depth:
                skip_depth = 0
            continue
        if skip_depth:
            continue
        if hexb:
            if uc_skip:
                uc_skip -= 1
                continue
            pending.append(int(hexb, 16))
            continue
        flush()
        if uni:
            v = int(uni)
            out.append(chr(v + 65536 if v < 0 else v))
            uc_skip = 1
        elif word:
            if word in ("par", "line", "tab", "cell", "row"):
                out.append(" ")
        elif sym:
            if sym == "*" and skip_destinations and i > 0 and tokens[i - 1].group(6) == "{" and depth > 1:
                skip_depth = depth
            elif sym in "\\{}":
                out.append(sym)
            elif sym == "~":
                out.append(" ")
        elif text:
            if uc_skip:
                text = text[1:]
                uc_skip = 0
            out.append(text)
    flush()
    return re.sub(r"\s+", " ", "".join(out)).strip()


def _inner(group: str, word: str) -> str:
    """Inhalt einer Gruppe ohne das einleitende Steuerwort."""
    m = re.match(r"\{(?:\\\*)?\\" + word + r"-?\d* ?", group)
    return group[m.end() if m else 1:-1]


def _hex_payload(group: str) -> bytes:
    """Hex-Daten am Ende einer \\objdata- oder \\pict-Gruppe (verschachtelte Gruppen und Steuerwörter entfernt)."""
    body = group[1:-1]
    out = []
    pos = 0
    while pos < len(body):
        i = body.find("{", pos)
        if i < 0:
            out.append(body[pos:])
            break
        out.append(body[pos:i])
        pos = group_end(body, i)
    s = re.sub(r"\\[a-zA-Z]+-?\d* ?", " ", " ".join(out))  # Leerzeichen: Gruppe trennt Steuerwort und Daten
    hexs = re.sub(r"[^0-9a-fA-F]", "", s)
    if len(hexs) % 2:
        hexs = hexs[:-1]
    try:
        return bytes.fromhex(hexs)
    except ValueError:
        return b""


def parse_ole1(data: bytes) -> dict | None:
    """OLE1-Objekt aus \\objdata: Klasse, verknüpfte Datei (Topic) und eingebettete Nutzdaten."""
    try:
        pos = 4
        fmt_id = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        vals = []
        for _ in range(3):
            n = struct.unpack_from("<I", data, pos)[0]
            if n > 65536:
                return None
            vals.append(data[pos + 4:pos + 4 + n].rstrip(b"\x00").decode("cp1252", "replace"))
            pos += 4 + n
        out = {"format": fmt_id, "class": vals[0], "topic": vals[1], "item": vals[2], "native": b""}
        if fmt_id == 2:
            n = struct.unpack_from("<I", data, pos)[0]
            out["native"] = data[pos + 4:pos + 4 + n]
        return out
    except (struct.error, IndexError):
        return None


class RtfDetails:
    name = "RTF-Details"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "rtf" and f.size > 0

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        text = bytes(f.data[:MAX_RTF]).decode("latin-1")
        m = re.search(r"\\ansicpg(\d+)", text[:4096])
        cp = f"cp{m.group(1)}" if m else "cp1252"
        try:
            "".encode(cp)
        except LookupError:
            cp = "cp1252"
        if m and cp != "cp1252":
            r.add(G_DOC, "Zeichensatz", f"Codepage {m.group(1)}", risk=RISK_INFO,
                  note="Spracheinstellung des Rechners, auf dem die Datei entstand")
        m = re.search(r"\\deflang(\d+)", text[:65536])
        if m and int(m.group(1)) in _LCID:
            r.add(G_DOC, "Sprache (Standard)", _LCID[int(m.group(1))], risk=RISK_INFO)
        for g in groups(text, "generator", 3):
            r.add(G_DOC, "Erzeugt mit", plain(_inner(g, "generator"), cp).rstrip(";"), risk=RISK_INFO,
                  cat=CAT_SOFTWARE)
        for g in groups(text, "revtbl", 1):
            names = [plain(x, cp).rstrip(";") for x in re.findall(r"\{[^{}]*\}", _inner(g, "revtbl"))]
            for n in names:
                if n and n.lower() != "unknown":
                    r.add(G_REV, "Autor von Änderungen", n, risk=RISK_WARN, cat=CAT_PERSON)
        for g in groups(text, "rsidtbl", 1):
            n = len(re.findall(r"\\rsid\d+", g))
            if n:
                r.add(G_DOC, "Bearbeitungssitzungen (rsid)", fmt.num(n),
                      note="Word vergibt pro Sitzung eine Kennung; die Zahl zeigt, wie oft bearbeitet wurde")
        for g in groups(text, "template", 3):
            add_path(r, G_LINK, "Vorlage", plain(_inner(g, "template"), cp))
        authors = [plain(_inner(g, "atnauthor"), cp) for g in groups(text, "atnauthor", MAX_ITEMS)]
        ids = [plain(_inner(g, "atnid"), cp) for g in groups(text, "atnid", MAX_ITEMS)]
        for a in dict.fromkeys(authors):
            if a:
                r.add(G_COMM, "Kommentar-Autor", a, risk=RISK_WARN, cat=CAT_PERSON)
        if not authors:
            for a in dict.fromkeys(ids):
                if a:
                    r.add(G_COMM, "Kommentar-Kürzel", a, risk=RISK_WARN, cat=CAT_PERSON)
        for i, g in enumerate(groups(text, "annotation", MAX_ITEMS), 1):
            t = plain(_inner(g, "annotation"), cp)
            if t:
                r.add(G_COMM, f"Kommentar {i}", t[:MAX_SHOW_TEXT], risk=RISK_WARN, cat=CAT_TEXT)
        for label, pattern, cat, warn in (
                ("Gelöschter Text (noch in der Datei)", r"\{(?:\\[a-zA-Z]+-?\d* ?)*?\\deleted(?![a-zA-Z0-9])",
                 CAT_HIDDEN, "RTF: gelöschter Text steht noch in der Datei (Änderungsverfolgung)"),
                ("Versteckter Text", r"\{(?:\\[a-zA-Z]+-?\d* ?)*?\\v(?![a-zA-Z0-9])", CAT_HIDDEN,
                 "RTF: versteckter (ausgeblendeter) Text vorhanden")):
            found = []
            for mm in re.finditer(pattern, text):
                t = plain(text[mm.start():group_end(text, mm.start())], cp)
                if t:
                    found.append(t)
                if len(found) >= 200:
                    break
            if found:
                joined = " ¦ ".join(found)
                r.add(G_REV if "Gelöscht" in label else G_DOC, label, joined[:MAX_SHOW_TEXT], risk=RISK_WARN, cat=cat)
                r.warnings.append(warn)
        for g in groups(text, "userprops", 1):
            for pm in re.finditer(r"\{\\propname ([^}]*)\}.*?\{\\staticval ([^}]*)\}", g, re.S):
                r.add(G_DOC, f"Eigene Eigenschaft „{plain(pm.group(1), cp)}“", plain(pm.group(2), cp),
                      risk=RISK_WARN, cat=CAT_TEXT)
        paths: list[str] = []
        for g in groups(text, "fldinst", 2000):
            for p in find_paths(plain(_inner(g, "fldinst"), cp).replace("\\\\", "\\"), 10):
                if p not in paths:
                    paths.append(p)
        for p in paths[:50]:
            add_path(r, G_LINK, "Pfad in einem Feld", p, "z. B. verknüpftes Bild oder eingebundene Datei")
        self._objects(text, cp, f, ctx, r)
        self._pictures(text, f, ctx, r)
        return r

    def _objects(self, text: str, cp: str, f: FileInput, ctx: Context, r: AnalyzerResult) -> None:
        n = 0
        for g in groups(text, "object", MAX_OBJECTS):
            n += 1
            cls = next((plain(_inner(x, "objclass"), cp) for x in groups(g, "objclass", 1)), "")
            data_groups = groups(g, "objdata", 1)
            info = parse_ole1(_hex_payload(data_groups[0])) if data_groups else None
            label = f"Objekt {n}"
            r.add(G_PKG, label, (cls or (info or {}).get("class") or "unbekannt") +
                  (", verknüpft" if info and info["format"] == 1 else ""))
            if not info:
                continue
            if info["format"] == 1 and info["topic"]:
                add_path(r, G_PKG, f"{label}: verknüpfte Datei", info["topic"])
            native = info["native"]
            if not native:
                continue
            if info["class"] == "Package":
                pkg = parse_ole10native(struct.pack("<I", len(native)) + native) or {}
                if pkg.get("name"):
                    r.add(G_PKG, f"{label}: Original-Dateiname", pkg["name"], risk=RISK_WARN, cat=CAT_TEXT)
                for key, lab in (("src", "Original-Pfad"), ("temp", "Temporärer Pfad")):
                    if pkg.get(key):
                        add_path(r, G_PKG, f"{label}: {lab}", pkg[key])
                payload = pkg.get("payload", b"")
                if payload:
                    base = (pkg.get("name") or "paket.bin").replace("\\", "/").rsplit("/", 1)[-1]
                    add_child(f, ctx, r.children, base, payload, "RTF-Objekt (Paket)")
            else:
                kind = detect_bytes(native[:0x8010], size=len(native))
                ext = kind.extensions[0] if kind and kind.extensions else "bin"
                add_child(f, ctx, r.children, f"objekt_{n}.{ext}", native, f"RTF-Objekt ({info['class']})")
        if n:
            r.warnings.append(f"RTF enthält {n} eingebettete(s) Objekt(e)")

    def _pictures(self, text: str, f: FileInput, ctx: Context, r: AnalyzerResult) -> None:
        counts: dict[str, int] = {}
        for i, g in enumerate(groups(text, "pict", 200), 1):
            head = g[:400]
            kind = next((k for k in _PICT_EXT if re.search(r"\\" + k + r"(?![a-zA-Z])", head)), "")
            ext = _PICT_EXT.get(kind, "bin")
            counts[ext] = counts.get(ext, 0) + 1
            if ext in ("jpg", "png") and sum(1 for c in r.children if c.origin == "RTF-Bild") < 50:
                data = _hex_payload(g)
                if data:
                    add_child(f, ctx, r.children, f"bild_{i}.{ext}", data, "RTF-Bild",
                              note="Bilddaten unverändert, so wie sie eingefügt wurden")
        if counts:
            r.add(G_DOC, "Bilder", ", ".join(f"{fmt.num(n)}× {k.upper()}" for k, n in counts.items()),
                  note="JPEG- und PNG-Bilder werden mit untersucht (oft samt ihren Metadaten)")
