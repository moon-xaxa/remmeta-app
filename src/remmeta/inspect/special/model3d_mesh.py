"""Reine Formdaten: STL, OBJ/MTL, PLY (Teil von ``model3d.py``)."""

from __future__ import annotations

import array
import math
import re
import struct
import sys

from .. import fmt
from ..base import FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from ..sensitive import CAT_TEXT, CAT_TIME
from .docutil import add_path, user_of_path
from .model3d_base import _PATHLIKE, G, G_PATHS, MAX_PARSE, _bbox, _names, _ref, _software


# --- STL --------------------------------------------------------------------------------------------------------------

def _stl_column(b, off: int, end: int, width: int, n: int, code: str) -> array.array:
    """Einen Wert je 50-Byte-Dreieck als Zahlenreihe (Little Endian)."""
    raw = bytearray(width * n)
    for i in range(width):
        raw[i::width] = b[off + i:end:50]
    col = array.array(code, raw)
    if sys.byteorder == "big":
        col.byteswap()
    return col


def _stl(f: FileInput, r: AnalyzerResult) -> None:
    b = f.data
    n = struct.unpack("<I", b[80:84])[0] if f.size >= 84 else 0
    # SolidWorks u. a. schreiben „solid Name“ auch in den Kopf binärer STL; Text-STL hat „facet“ gleich danach
    texty = bytes(b[:5]).lower() == b"solid" and b"facet" in bytes(b[:600]).lower()
    binary = f.size >= 84 and 84 + 50 * n <= f.size and (84 + 50 * n == f.size or not texty)
    if binary:
        head = bytes(b[:80]).split(b"\x00")[0].decode("latin-1").strip()
        r.add(G, "Format", "STL (binär)")
        if head:
            if not _software(r, head, "aus der Kopfzeile (80 Zeichen, frei wählbar)"):
                r.add(G, "Kopfzeile", head, risk=RISK_INFO, cat=CAT_TEXT,
                      note="frei wählbarer Text; Programme schreiben Namen, Pfade oder sich selbst hinein")
            if re.search(r"COLOR=(.{4}).*?MATERIAL=", bytes(b[:80]).decode("latin-1"), re.S):
                r.add(G, "Farbangaben", "Materialise-Magics-Format (COLOR=/MATERIAL= im Kopf)")
            if user_of_path(head):
                add_path(r, G_PATHS, "Pfad in der Kopfzeile", head)
        r.add(G, "Dreiecke", fmt.num(n))
        end = 84 + 50 * n
        if end < f.size:
            r.add(G, "Daten nach dem Ende", fmt.size(f.size - end), risk=RISK_WARN, note="gehören nicht zum Modell")
        mins, maxs = [math.inf] * 3, [-math.inf] * 3
        colored = 0
        limit = min(n, 10_000_000)
        end = 84 + 50 * limit
        if limit:
            # Spalten per Schrittweiten-Slicing herausziehen (alles in C, 4 Mio. Dreiecke ≈ 1 s)
            for v in range(3):
                for c in range(3):
                    col = _stl_column(b, 84 + 12 + 12 * v + 4 * c, end, 4, limit, "f")
                    mins[c], maxs[c] = min(mins[c], min(col)), max(maxs[c], max(col))
            colored = limit - _stl_column(b, 84 + 48, end, 2, limit, "H").count(0)
        _bbox(r, mins, maxs)
        if limit < n:
            r.add(G, "Hinweis", f"Abmessungen aus den ersten {fmt.num(limit)} Dreiecken")
        if colored:
            r.add(G, "Farben je Dreieck", f"{fmt.num(colored)} Dreiecke (Attribut-Bytes, z. B. VisCAM/SolidView)")
        return
    text = bytes(b[:MAX_PARSE]).decode("utf-8", "replace")
    r.add(G, "Format", "STL (Text)")
    solids = re.findall(r"^\s*solid[ \t]*(.*)$", text, re.M | re.I)
    _names(r, "Körper (solid)", [s.strip() for s in solids])
    for s in solids:
        if s.strip():
            _software(r, s)
            if _PATHLIKE.match(s.strip()):
                add_path(r, G_PATHS, "Pfad als Name", s.strip())
    r.add(G, "Dreiecke", fmt.num(len(re.findall(r"^\s*facet\b", text, re.M | re.I))))
    coords = re.findall(r"^\s*vertex\s+(\S+)\s+(\S+)\s+(\S+)", text, re.M | re.I)
    try:
        pts = [tuple(float(x) for x in c) for c in coords[:6_000_000]]
        if pts:
            _bbox(r, [min(p[i] for p in pts) for i in range(3)], [max(p[i] for p in pts) for i in range(3)])
    except ValueError:
        pass


# --- OBJ/MTL ----------------------------------------------------------------------------------------------------------

def _comments(r: AnalyzerResult, text: str, prefix: str = "#", limit: int = 15) -> None:
    lines = [ln.strip()[len(prefix):].strip() for ln in text.splitlines()[:5000] if ln.strip().startswith(prefix)]
    # Zählzeilen („762 vertices“, „98 triangles in group“) sind Technik, keine Herkunft
    lines = list(dict.fromkeys(ln for ln in lines if ln and not re.fullmatch(r"[\d.,]+(?:\s+[A-Za-z]+){1,4}", ln)))
    for ln in lines[:limit]:
        made = any(x.name == "Erstellt mit" for x in r.groups.get(G, []))
        if made or not _software(r, ln):
            r.add(G, "Kommentar", ln[:300], risk=RISK_INFO, cat=CAT_TEXT)
        for m in re.finditer(r"'([^']+\.\w{2,6})'|\"([^\"]+\.\w{2,6})\"", ln):
            p = m.group(1) or m.group(2)
            _ref(r, "Quelldatei (Kommentar)", p, "Name der Datei, aus der exportiert wurde")
        for m in re.finditer(r"(?:[A-Za-z]:\\|/(?:Users|home)/)[^\s'\"]+", ln):
            _ref(r, "Pfad im Kommentar", m.group(0))
        if (d := re.search(r"(\d{1,2}[./]\d{1,2}[./]\d{2,4}\s+\d{1,2}:\d{2}(?::\d{2})?)", ln)):
            r.add(G, "Zeitangabe im Kommentar", d.group(1), risk=RISK_INFO, cat=CAT_TIME)
    if len(lines) > limit:
        r.add(G, "Weitere Kommentare", fmt.num(len(lines) - limit))


def _obj(f: FileInput, r: AnalyzerResult) -> None:
    text = bytes(f.data[:MAX_PARSE]).decode("utf-8", "replace")
    r.add(G, "Format", "Wavefront OBJ")
    _comments(r, text)
    counts: dict[str, int] = {}
    objects, groups, mats, libs = [], [], [], []
    for m in re.finditer(r"^(v|vt|vn|f|l|p|o|g|usemtl|mtllib|s)\s+(.*)$", text, re.M):
        k = m.group(1)
        counts[k] = counts.get(k, 0) + 1
        if k == "o":
            objects.append(m.group(2))
        elif k == "g" and len(groups) < 5000:
            groups.append(m.group(2))
        elif k == "usemtl":
            mats.append(m.group(2))
        elif k == "mtllib":
            libs.append(m.group(2))
    parts = [f"{fmt.num(counts.get(k, 0))} {label}" for k, label in (("v", "Punkte"), ("f", "Flächen"),
                                                                     ("vt", "Texturkoordinaten"), ("vn", "Normalen"))
             if counts.get(k)]
    r.add(G, "Inhalt", ", ".join(parts) or "leer")
    _names(r, "Objekte", objects)
    _names(r, "Gruppen", groups)
    _names(r, "Materialien", mats)
    for lib in dict.fromkeys(libs):
        _ref(r, "Materialdatei", lib)
    if f.is_top and f.origin == "":
        for lib in dict.fromkeys(libs):
            side = f.path.parent / lib.strip()
            try:
                same_dir = side.resolve().parent == f.path.parent.resolve()
                if side.is_file() and side.stat().st_size < 16 << 20 and same_dir:
                    r.add(G_PATHS, "Materialdatei daneben", side.name + " (mitgelesen)")
                    _mtl_text(r, side.read_bytes().decode("utf-8", "replace"), comments=False)
            except OSError:
                pass


def _mtl_text(r: AnalyzerResult, text: str, comments: bool = True) -> None:
    if comments:
        _comments(r, text, limit=5)
    _names(r, "Materialien (MTL)", re.findall(r"^\s*newmtl\s+(.+)$", text, re.M))
    for m in re.finditer(r"^\s*(map_\w+|bump|disp|decal|refl|norm)\s+(.+)$", text, re.M):
        _ref(r, f"Textur ({m.group(1)})", _mtl_path(m.group(2)))


# Optionen vor dem Dateinamen und wie viele Werte sie haben (-o/-s/-t: 1–3 Zahlen)
_MTL_OPTS = {"blendu": 1, "blendv": 1, "cc": 1, "clamp": 1, "imfchan": 1, "type": 1, "bm": 1, "boost": 1,
             "texres": 1, "mm": 2, "o": 3, "s": 3, "t": 3}


def _mtl_path(val: str) -> str:
    """„-clamp on -o 0 0 0 C:\\Meine Texturen\\holz.jpg“ → Pfad (darf Leerzeichen enthalten)."""
    toks = list(re.finditer(r"\S+", val))
    i = 0
    while i < len(toks) and toks[i].group(0).startswith("-") and toks[i].group(0)[1:].lower() in _MTL_OPTS:
        n = _MTL_OPTS[toks[i].group(0)[1:].lower()]
        i += 1
        for _ in range(n):
            t = toks[i].group(0) if i < len(toks) else "-"
            if re.fullmatch(r"-?[\d.]+(?:e-?\d+)?", t, re.I) or (n == 1 and not t.startswith("-")):
                i += 1
            else:
                break
    return val[toks[i].start():].strip() if i < len(toks) else ""


def _mtl(f: FileInput, r: AnalyzerResult) -> None:
    r.add(G, "Format", "Wavefront-Materialdatei (MTL)")
    _mtl_text(r, bytes(f.data[:MAX_PARSE]).decode("utf-8", "replace"))


# --- PLY --------------------------------------------------------------------------------------------------------------

def _ply(f: FileInput, r: AnalyzerResult) -> None:
    head = bytes(f.data[:65536])
    end = head.find(b"end_header")
    text = head[:end if end > 0 else len(head)].decode("latin-1")
    fm = re.search(r"^format\s+(\S+)\s+(\S+)", text, re.M)
    r.add(G, "Format", f"PLY ({fm.group(1).replace('_', ' ')}, {fm.group(2)})" if fm else "PLY")
    for m in re.finditer(r"^(comment|obj_info)\s+(.*)$", text, re.M):
        val = m.group(2).strip()
        if re.match(r"TextureFile\s", val, re.I):
            _ref(r, "Textur", val.split(None, 1)[1])
        elif not _software(r, val):
            r.add(G, "Kommentar" if m.group(1) == "comment" else "Objekt-Info", val[:300], risk=RISK_INFO,
                  cat=CAT_TEXT)
    els = re.findall(r"^element\s+(\S+)\s+(\d+)", text, re.M)
    if els:
        r.add(G, "Inhalt", ", ".join(f"{fmt.num(int(n))} {name}" for name, n in els))
    props = re.findall(r"^property\s+(?:list\s+\S+\s+)?\S+\s+(\S+)", text, re.M)
    if any(p in ("red", "r", "diffuse_red") for p in props):
        r.add(G, "Farben je Punkt", "ja", note="typisch für 3D-Scans: zeigt das Aussehen des gescannten Objekts")
