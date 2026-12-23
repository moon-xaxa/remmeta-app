"""3D-Modelle und CAD: STL, OBJ/MTL, glTF/GLB, FBX, Blender, DXF/DWG, PLY, STEP, 3MF, COLLADA.

Was 3D- und CAD-Dateien verraten: das **Programm** (oft mit Version), **Pfade zu Texturen und Quelldateien**
(mit Benutzername), bei FBX den Speicherort der Originaldatei und Zeitstempel, bei Blender den **Pfad, unter dem
die Datei gespeichert wurde**, und ein Vorschaubild der Szene, bei DXF/DWG den **Benutzernamen des letzten
Speicherns** und die Bearbeitungszeit, bei STEP **Autor und Firma**, bei 3MF (3D-Druck) Designer- und Konto-Kennungen
des Slicers. Eigene kleine Leser: die verbreiteten Bibliotheken (trimesh, ezdxf, pygltflib) bringen große
Abhängigkeiten mit (numpy) und lesen gerade die Kopf- und Metadaten nicht vollständig.
"""

from __future__ import annotations

import array
import base64
import datetime as dt
import io
import json
import math
import re
import struct
import sys
import zipfile
from urllib.parse import unquote

from .. import fmt
from ..base import Context, FileInput, ZIP_ERRORS
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from ..sensitive import CAT_LINK_ID, CAT_PERSON, CAT_PLACE, CAT_SOFTWARE, CAT_TEXT, CAT_TIME
from .docutil import EMAIL_RE, add_child, add_path, attr, local, parse_xml, text_of, user_of_path

G = "3D/CAD-Datei"
G_PATHS = "3D/CAD: Dateiverweise"
G_NAMES = "3D/CAD: Objekte und Materialien"
G_MORE = "3D/CAD: weitere Angaben"
KINDS = ("stl", "obj3d", "mtl", "gltf", "glb", "fbx", "blend", "dxf", "dwg", "ply", "step", "3mf", "dae")
MAX_FILE = 2 << 30
MAX_PARSE = 256 << 20  # mehr wird für Zählungen und Namen nicht gelesen
MAX_NAMES = 40

_SOFTWARE = re.compile(
    r"(Blender|3ds ?Max|Autodesk|Maya|Cinema ?4D|MAXON|Houdini|ZBrush|SketchUp|Rhino(?:ceros)?|SolidWorks|"
    r"Fusion ?360|Inventor|AutoCAD|Revit|FreeCAD|OpenSCAD|Onshape|CATIA|Siemens NX|Creo|Pro/ENGINEER|Tinkercad|"
    r"MeshLab|VCGLIB|Meshmixer|Netfabb|Materialise|Magics|PrusaSlicer|Slic3r|SuperSlicer|Bambu ?Studio|OrcaSlicer|"
    r"Cura|Simplify3D|LibreCAD|QCAD|DraftSight|BricsCAD|ArchiCAD|Vectorworks|Substance|Unity|Unreal|Godot|"
    r"three\.js|Khronos|glTF-Transform|gltfpack|Sketchfab|Polycam|Scaniverse|RealityCapture|Meshroom|Metashape|"
    r"Agisoft|Luma|KIRI|Qlone|Trnio|Photogrammetry|Shapr3D|Nomad|Wavefront|Assimp|FBX SDK|COLLADA|OpenCOLLADA|"
    r"SpaceClaim|Solid Edge|ST-DEVELOPER|STEP Tools|Open CASCADE|Rhino3D|Vectary|Spline|Womp|Gravity Sketch|"
    r"Adobe|Mixamo|Daz|Poser|MakeHuman|Marvelous|Clo3D|Plasticity|Moi3D|Cascadeur|dxfrw|ezdxf|dxflib|Teigha|ODA|"
    r"LightWave|MilkShape|Modo|Softimage|trueSpace|Lift)[^\n\r\"',;)]{0,40}", re.I)
_SCAN_APPS = re.compile(r"Polycam|Scaniverse|RealityCapture|Meshroom|Metashape|Agisoft|Luma|KIRI|Qlone|Trnio|"
                        r"Photogrammetry|Object Capture", re.I)
_PATHLIKE = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|/|file:)")


def _software(r: AnalyzerResult, text: str, note: str = "", group: str = G) -> bool:
    m = _SOFTWARE.search(text)
    if not m:
        return False
    val = text.strip()[:200]
    if any(f.name == "Erstellt mit" and f.value == val for f in r.groups.get(group, [])):
        return True
    r.add(group, "Erstellt mit", val, risk=RISK_INFO, cat=CAT_SOFTWARE, note=note)
    if _SCAN_APPS.search(text):
        r.add(group, "Hinweis", "mit einer Scan-App bzw. per Fotogrammetrie erstellt", risk=RISK_INFO,
              note="das Modell zeigt einen echten Gegenstand oder Raum; Texturen sind Fotos davon")
    return True


def _ref(r: AnalyzerResult, label: str, path: str, note: str = "") -> None:
    """Verweis auf eine andere Datei: absolute Pfade (mit Benutzername) gelb, relative nur als Info."""
    path = path.strip().strip('"')[:500]
    if not path:
        return
    if any(f.value == path for f in r.groups.get(G_PATHS, [])):
        return
    if _PATHLIKE.match(path) and not path.startswith("//"):
        add_path(r, G_PATHS, label, path, note)
    else:
        r.add(G_PATHS, label, path, risk=RISK_INFO, note=note or "relativer Verweis (Dateiname aus dem Projekt)")


def _names(r: AnalyzerResult, label: str, names: list[str]) -> None:
    names = [n for n in dict.fromkeys(n.strip() for n in names) if n]
    if not names:
        return
    more = len(names) - MAX_NAMES
    shown = ", ".join(names[:MAX_NAMES]) + (f" … (+{fmt.num(more)})" if more > 0 else "")
    r.add(G_NAMES, f"{label} ({fmt.num(len(names))})", shown[:3000], risk=RISK_INFO, cat=CAT_TEXT,
          note="Namen vergibt meist der Ersteller; sie können Personen, Orte oder Projekte nennen")


def _bbox(r: AnalyzerResult, mins: list[float], maxs: list[float], unit: str = "") -> None:
    if not mins or any(math.isinf(x) or math.isnan(x) for x in mins + maxs):
        return
    dims = [b - a for a, b in zip(mins, maxs, strict=False)]
    r.add(G, "Abmessungen", " × ".join(fmt.num(d, 2, strip=True) for d in dims) + (f" {unit}" if unit else
                                                                                       " (Einheit nicht gespeichert)"))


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


# --- glTF/GLB ---------------------------------------------------------------------------------------------------------

_GLTF_PERSON = re.compile(r"author|creator|artist|owner|user|designer|email|contact|copyright", re.I)


def _flat(prefix: str, v, out: list[tuple[str, str]], depth: int = 0) -> None:
    if len(out) > 60 or depth > 6:
        return
    if isinstance(v, dict):
        for k, x in v.items():
            _flat(f"{prefix}.{k}" if prefix else str(k), x, out, depth + 1)
    elif isinstance(v, list):
        if all(not isinstance(x, (dict, list)) for x in v):
            out.append((prefix, ", ".join(str(x) for x in v[:20])))
        else:
            for i, x in enumerate(v[:10]):
                _flat(f"{prefix}[{i}]", x, out, depth + 1)
    else:
        out.append((prefix, str(v)))


def _gltf(f: FileInput, ctx: Context, r: AnalyzerResult, children: list) -> None:
    b = f.data
    binchunk = None
    if f.kind.kind == "glb":
        magic, version, length = struct.unpack("<4sII", b[:12])
        r.add(G, "Format", f"glTF {version}.0 binär (GLB)")
        pos, js = 12, None
        while pos + 8 <= min(length, f.size):
            clen, ctype = struct.unpack("<I4s", b[pos:pos + 8])
            data = b[pos + 8:pos + 8 + clen]
            if ctype == b"JSON":
                js = bytes(data)
            elif ctype == b"BIN\x00":
                binchunk = (pos + 8, clen)
            pos += 8 + clen + (-clen % 4)
        if length > f.size:
            r.add(G, "Hinweis", f"Kopf nennt {fmt.size(length)}, Datei hat nur {fmt.size(f.size)} – abgeschnitten?")
        if length < f.size:
            r.add(G, "Daten nach dem Ende", fmt.size(f.size - length), risk=RISK_WARN)
        if js is None:
            r.add(G, "Fehler", "kein JSON-Teil")
            return
    else:
        js = bytes(b[:MAX_PARSE])
        r.add(G, "Format", "glTF (JSON)")
    try:
        doc = json.loads(js.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        r.add(G, "Fehler", f"JSON nicht lesbar ({str(e)[:100]})")
        return
    if not isinstance(doc, dict):
        return
    for k in ("scenes", "nodes", "meshes", "materials", "textures", "images", "animations", "skins", "cameras",
              "buffers", "bufferViews"):
        if isinstance(doc.get(k), dict):  # glTF 1.0: Objekte mit Kennung statt Listen
            doc[k] = [dict(v, name=v.get("name") or key) if isinstance(v, dict) else v for key, v in doc[k].items()]
    asset = doc.get("asset") if isinstance(doc.get("asset"), dict) else {}
    if asset.get("version"):
        r.groups[G][-1].value += f", Version {asset['version']}" if f.kind.kind == "gltf" else ""
    if asset.get("generator"):
        r.add(G, "Erstellt mit", str(asset["generator"])[:200], risk=RISK_INFO, cat=CAT_SOFTWARE)
        if _SCAN_APPS.search(str(asset["generator"])):
            _software(r, str(asset["generator"]))
    if asset.get("copyright"):
        r.add(G, "Urheberrecht", str(asset["copyright"])[:300], risk=RISK_WARN, cat=CAT_PERSON)
    for scope, extras in (("asset", asset.get("extras")), ("Datei", doc.get("extras"))):
        if isinstance(extras, dict):
            flat: list[tuple[str, str]] = []
            _flat("", extras, flat)
            for k, v in flat:
                personal = bool(_GLTF_PERSON.search(k) or EMAIL_RE.search(v))
                r.add(G, f"Zusatzangabe ({scope}): {k}", v[:300], risk=RISK_WARN if personal else RISK_INFO,
                      cat=CAT_PERSON if personal else CAT_TEXT,
                      note="z. B. von Sketchfab: Autor, Titel, Quelle, Lizenz" if scope == "asset" else "")
    exts = doc.get("extensionsUsed") if isinstance(doc.get("extensionsUsed"), list) else []
    if exts:
        r.add(G_MORE, "Erweiterungen", ", ".join(str(x) for x in exts[:30]),
              note="Herstellerkürzel (z. B. ADOBE_, MSFT_, FB_, AGI_) verraten Programme")
    xmp = (doc.get("extensions") or {}).get("KHR_xmp_json_ld") if isinstance(doc.get("extensions"), dict) else None
    if isinstance(xmp, dict):
        for i, packet in enumerate(xmp["packets"] if isinstance(xmp.get("packets"), list) else []):
            flat = []
            _flat("", packet, flat)
            for k, v in flat:
                if k.startswith("@context") or k.endswith("@type"):
                    continue
                personal = bool(_GLTF_PERSON.search(k)) and "tool" not in k.lower()
                r.add(G, f"XMP {i + 1}: {k}", v[:300], risk=RISK_WARN if personal else RISK_INFO,
                      cat=CAT_PERSON if personal else CAT_TEXT)
    counts = [(k, label) for k, label in (("scenes", "Szenen"), ("nodes", "Knoten"), ("meshes", "Netze"),
                                          ("materials", "Materialien"), ("textures", "Texturen"),
                                          ("images", "Bilder"), ("animations", "Animationen"), ("skins", "Skelette"),
                                          ("cameras", "Kameras"))
              if isinstance(doc.get(k), list) and doc[k]]
    r.add(G, "Inhalt", ", ".join(f"{fmt.num(len(doc[k]))} {label}" for k, label in counts) or "leer")
    for key, label in (("nodes", "Knoten"), ("meshes", "Netze"), ("materials", "Materialien"),
                       ("animations", "Animationen"), ("cameras", "Kameras"), ("scenes", "Szenen")):
        items = doc.get(key) if isinstance(doc.get(key), list) else []
        _names(r, label, [str(x.get("name")) for x in items if isinstance(x, dict) and x.get("name")])
    images = doc.get("images") if isinstance(doc.get("images"), list) else []
    views = doc.get("bufferViews") if isinstance(doc.get("bufferViews"), list) else []
    for i, img in enumerate(images):
        if not isinstance(img, dict):
            continue
        name = str(img.get("name") or f"bild_{i}")
        uri = img.get("uri")
        ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/ktx2": ".ktx2"}.get(
            str(img.get("mimeType")), "")
        if isinstance(uri, str) and uri.startswith("data:"):
            try:
                data = base64.b64decode(uri.split(",", 1)[1])
            except (ValueError, IndexError):
                continue
            add_child(f, ctx, children, name + ext, data, "glTF: eingebettetes Bild (data:-Adresse)")
        elif isinstance(uri, str):
            _ref(r, "Bilddatei", unquote(uri))
        elif isinstance(img.get("bufferView"), int) and binchunk and 0 <= img["bufferView"] < len(views):
            bv = views[img["bufferView"]]
            if not isinstance(bv, dict) or not all(isinstance(bv.get(k, 0), int) for k in ("byteOffset", "byteLength")):
                continue
            off, ln = binchunk[0] + bv.get("byteOffset", 0), bv.get("byteLength", 0)
            if 0 < ln and binchunk[0] <= off and off + ln <= f.size:
                add_child(f, ctx, children, name + ext, bytes(b[off:off + ln]), "GLB: eingebettetes Bild")
    if images:
        emb = sum(1 for x in images if isinstance(x, dict) and "uri" not in x) + \
            sum(1 for x in images if isinstance(x, dict) and str(x.get("uri", "")).startswith("data:"))
        r.add(G, "Bilder (Texturen)", f"{fmt.num(len(images))}, davon {fmt.num(emb)} eingebettet"
              + (" (als eingebettete Dateien untersucht)" if emb else ""))
    for buf in doc.get("buffers") if isinstance(doc.get("buffers"), list) else []:
        if isinstance(buf, dict) and isinstance(buf.get("uri"), str) and not buf["uri"].startswith("data:"):
            _ref(r, "Datenpuffer", unquote(buf["uri"]))
    _gltf_object_extras(r, doc)


def _gltf_object_extras(r: AnalyzerResult, doc: dict) -> None:
    """„extras“ an Knoten, Netzen, Materialien, Szenen: eigene Eigenschaften aus dem 3D-Programm (Blender: Custom
    Properties), oft Notizen, Kunden- oder Projektnamen."""
    shown = 0
    for key, label in (("scenes", "Szene"), ("nodes", "Knoten"), ("meshes", "Netz"), ("materials", "Material")):
        for i, item in enumerate(doc.get(key) or []):
            if not isinstance(item, dict) or not isinstance(item.get("extras"), dict) or not item["extras"]:
                continue
            flat: list[tuple[str, str]] = []
            _flat("", item["extras"], flat)
            who = str(item.get("name") or i)
            for k, v in flat:
                if shown >= 30:
                    r.add(G_MORE, "Weitere Zusatzangaben", "nicht alle gezeigt")
                    return
                personal = bool(_GLTF_PERSON.search(k) or EMAIL_RE.search(v))
                r.add(G_MORE, f"Zusatzangabe an {label} „{who[:60]}“: {k}", v[:300],
                      risk=RISK_WARN if personal else RISK_INFO, cat=CAT_PERSON if personal else CAT_TEXT,
                      note="eigene Eigenschaft aus dem 3D-Programm")
                shown += 1


# --- FBX --------------------------------------------------------------------------------------------------------------

class _FbxNode:
    __slots__ = ("name", "props", "children")

    def __init__(self, name: str, props: list, children: list):
        self.name, self.props, self.children = name, props, children

    def find(self, name: str):
        return next((c for c in self.children if c.name == name), None)


def _fbx_parse(b, version: int, limit_nodes: int = 400_000) -> tuple[list[_FbxNode], bool]:
    """Knotenbaum; bei mehr als limit_nodes Knoten wird abgebrochen, das bis dahin Gelesene bleibt (zweiter Wert)."""
    wide = version >= 7500
    hdr = 25 if wide else 13
    count = 0
    full = True

    def read_list(pos: int, end: int, depth: int) -> tuple[list[_FbxNode], int]:
        nonlocal count, full
        out = []
        while pos + hdr <= end and full:
            if wide:
                eo, nprops, plen = struct.unpack("<QQQ", b[pos:pos + 24])
                nlen = b[pos + 24]
            else:
                eo, nprops, plen = struct.unpack("<III", b[pos:pos + 12])
                nlen = b[pos + 12]
            if eo == 0:
                return out, pos + hdr
            if eo > end or eo <= pos or depth > 32:
                raise ValueError("FBX-Knoten kaputt")
            count += 1
            if count > limit_nodes:
                full = False
                break
            p = pos + hdr
            name = bytes(b[p:p + nlen]).decode("utf-8", "replace")
            p += nlen
            props = []
            pe = p + plen
            for _ in range(min(nprops, 64)):
                if p >= pe:
                    break
                t = b[p:p + 1]
                p += 1
                if t in (b"S", b"R"):
                    (n,) = struct.unpack("<I", b[p:p + 4])
                    raw = bytes(b[p + 4:p + 4 + min(n, 1 << 16)]) if t == b"S" else (p + 4, n)
                    props.append(raw.decode("utf-8", "replace") if t == b"S" else raw)
                    p += 4 + n
                elif t in (b"Y",):
                    props.append(struct.unpack("<h", b[p:p + 2])[0])
                    p += 2
                elif t in (b"C",):
                    props.append(b[p])
                    p += 1
                elif t in (b"I", b"F"):
                    props.append(struct.unpack("<i" if t == b"I" else "<f", b[p:p + 4])[0])
                    p += 4
                elif t in (b"D", b"L"):
                    props.append(struct.unpack("<d" if t == b"D" else "<q", b[p:p + 8])[0])
                    p += 8
                elif t in (b"f", b"d", b"l", b"i", b"b"):
                    _n, _enc, clen = struct.unpack("<III", b[p:p + 12])
                    props.append(None)
                    p += 12 + clen
                else:
                    break
            children, _ = read_list(pe, eo, depth + 1) if pe < eo else ([], eo)
            out.append(_FbxNode(name, props, children))
            pos = eo
        return out, pos

    nodes, _ = read_list(27, len(b), 0)
    return nodes, full


def _fbx_name(s) -> str:
    """„Name\\x00\\x01Klasse“ → „Name“ (Binär) bzw. „Klasse::Name“ → „Name“ (Text)."""
    s = str(s)
    if "\x00\x01" in s:
        return s.split("\x00\x01")[0]
    return s.split("::", 1)[-1]


_FBX_PROPS = {
    "DocumentUrl": "Gespeichert unter", "SrcDocumentUrl": "Quelldatei",
    "Original|ApplicationVendor": "Ursprung: Hersteller", "Original|ApplicationName": "Ursprung: Programm",
    "Original|ApplicationVersion": "Ursprung: Version", "Original|DateTime_GMT": "Ursprung: Zeit (UTC)",
    "Original|FileName": "Ursprung: Datei", "Original|ApplicationActiveProject": "Ursprung: aktives Projekt",
    "Original|ApplicationNativeFile": "Ursprung: Originaldatei",
    "LastSaved|ApplicationVendor": "Zuletzt gespeichert: Hersteller",
    "LastSaved|ApplicationName": "Zuletzt gespeichert: Programm",
    "LastSaved|ApplicationVersion": "Zuletzt gespeichert: Version",
    "LastSaved|DateTime_GMT": "Zuletzt gespeichert: Zeit (UTC)",
}


def _fbx_emit(r: AnalyzerResult, info: dict) -> None:
    """Gemeinsame Ausgabe für FBX binär und Text."""
    if info.get("creator"):
        r.add(G, "Erstellt mit", info["creator"][:200], risk=RISK_INFO, cat=CAT_SOFTWARE,
              note="Exportmodul bzw. FBX-Bibliothek")
    if info.get("created"):
        if m := re.fullmatch(r"(\d{4})-(\d{2})-(\d{2}) (\d{2}:\d{2}:\d{2})(?::\d+)?", info["created"]):
            info["created"] = f"{m.group(3)}.{m.group(2)}.{m.group(1)} {m.group(4)}"
        r.add(G, "Erstellt am", info["created"], risk=RISK_INFO, cat=CAT_TIME, note="Uhrzeit des Rechners beim Export")
    for k, v in info.get("meta", {}).items():
        if v:
            r.add(G, f"Metadaten: {k}", str(v)[:300], risk=RISK_WARN if k in ("Author", "Comment") else RISK_INFO,
                  cat=CAT_PERSON if k == "Author" else CAT_TEXT)
    for key, v in info.get("props", {}).items():
        if not v or str(v).startswith(("01/01/1970", "1970")) or str(v) == "/foobar.fbx":
            continue  # Platzhalter, z. B. vom FBX-Export in Blender
        label = _FBX_PROPS.get(key, key)
        if key.endswith(("Url", "FileName", "ActiveProject", "NativeFile")):
            _ref(r, label, str(v), "Speicherort auf dem Rechner des Erstellers")
        elif key.endswith("DateTime_GMT"):
            m = re.match(r"(\d{2})/(\d{2})/(\d{4}) (\d{2}:\d{2}:\d{2})", str(v))
            r.add(G, label, f"{m.group(2)}.{m.group(1)}.{m.group(3)} {m.group(4)}" if m else str(v), risk=RISK_INFO,
                  cat=CAT_TIME)
        else:
            r.add(G, label, str(v)[:200], risk=RISK_INFO, cat=CAT_SOFTWARE)
    if info.get("file_id"):
        r.add(G_MORE, "Datei-Kennung (FileId)", info["file_id"], cat=CAT_LINK_ID)
    if info.get("unit"):
        r.add(G_MORE, "Einheit", info["unit"])
    counts = info.get("counts", {})
    if counts:
        r.add(G, "Inhalt", ", ".join(f"{fmt.num(n)} {k}" for k, n in counts.items()))
    for label, names in info.get("names", {}).items():
        _names(r, label, names)
    for p in info.get("textures", []):
        _ref(r, "Textur", p)


_FBX_COUNT = {"Model": "Objekte", "Geometry": "Netze", "Material": "Materialien", "Texture": "Texturen",
              "Video": "Videos/Bilder", "AnimationStack": "Animationen", "Deformer": "Verformer"}


def _fbx_unit(scale) -> str:
    try:
        s = float(scale)
    except (TypeError, ValueError):
        return ""
    return {1.0: "Zentimeter", 100.0: "Meter", 0.1: "Millimeter", 2.54: "Zoll", 30.48: "Fuß"}.get(round(s, 4),
                                                                                              f"Faktor {s}")


def _fbx_binary(f: FileInput, ctx: Context, r: AnalyzerResult, children: list) -> None:
    b = f.data
    (version,) = struct.unpack("<I", b[23:27])
    r.add(G, "Format", f"FBX {version // 1000}.{version % 1000 // 100} (binär)")
    try:
        nodes, full = _fbx_parse(b, version)
    except (ValueError, struct.error, IndexError) as e:
        r.add(G, "Fehler", f"FBX-Aufbau nicht lesbar ({str(e)[:80]})")
        return
    if not full:
        r.add(G, "Hinweis", "sehr viele Knoten: nur die ersten 400.000 gelesen (Zählungen unvollständig)")
    top = {n.name: n for n in nodes}
    info: dict = {"props": {}, "meta": {}, "counts": {}, "names": {}, "textures": []}
    ext = top.get("FBXHeaderExtension")
    if ext:
        if (c := ext.find("Creator")) and c.props:
            info["creator"] = str(c.props[0])
        if (ts := ext.find("CreationTimeStamp")):
            v = {c.name: (c.props[0] if c.props else 0) for c in ts.children}
            try:
                info["created"] = f"{v['Day']:02d}.{v['Month']:02d}.{v['Year']} {v['Hour']:02d}:{v['Minute']:02d}:" \
                                  f"{v['Second']:02d}"
            except (KeyError, TypeError, ValueError):
                pass
    objs = top.get("Objects")
    # FBX 7: SceneInfo im Kopf; FBX 6: unter Objects, Eigenschaften als „Property“ mit vier statt fünf Werten
    si = (ext.find("SceneInfo") if ext else None) or (objs.find("SceneInfo") if objs else None)
    if si:
        if (md := si.find("MetaData")):
            info["meta"] = {c.name: c.props[0] for c in md.children if c.props and c.name != "Version"}
        for plist in (si.find("Properties70"), si.find("Properties60")):
            for p in plist.children if plist else []:
                i = 4 if p.name == "P" else 3
                if len(p.props) > i and str(p.props[0]) in _FBX_PROPS:
                    info["props"][str(p.props[0])] = p.props[i]
    if (c := top.get("Creator")) and c.props and not info.get("creator"):
        info["creator"] = str(c.props[0])
    if (c := top.get("CreationTime")) and c.props and not info.get("created"):
        info["created"] = str(c.props[0])
    if (c := top.get("FileId")) and c.props and isinstance(c.props[0], tuple):
        off, n = c.props[0]
        info["file_id"] = bytes(b[off:off + n]).hex()
    if (gs := top.get("GlobalSettings")) and (p70 := gs.find("Properties70")):
        for p in p70.children:
            if p.props and p.props[0] == "UnitScaleFactor" and len(p.props) >= 5:
                info["unit"] = _fbx_unit(p.props[4])
    names: dict[str, list[str]] = {}
    for o in objs.children if objs else []:
        if o.name in _FBX_COUNT:
            info["counts"][_FBX_COUNT[o.name]] = info["counts"].get(_FBX_COUNT[o.name], 0) + 1
            # FBX 7: (Kennung, „Name\x00\x01Klasse“, Art); FBX 6: („Klasse::Name“, Art)
            label = next((x for x in o.props[:2] if isinstance(x, str) and ("\x00\x01" in x or "::" in x)), None)
            if o.name in ("Model", "Material", "AnimationStack") and label is not None:
                names.setdefault(_FBX_COUNT[o.name], []).append(_fbx_name(label))
        if o.name in ("Texture", "Video"):
            for key in ("FileName", "Filename", "RelativeFilename"):
                if (c := o.find(key)) and c.props and c.props[0]:
                    info["textures"].append(str(c.props[0]))
            if o.name == "Video" and (c := o.find("Content")) and c.props and isinstance(c.props[0], tuple):
                off, n = c.props[0]
                fname = next((str(x.props[0]) for x in o.children if x.name in ("RelativeFilename", "Filename")
                              and x.props), "") or _fbx_name(o.props[1] if len(o.props) > 1 else "medien")
                if n > 0:
                    add_child(f, ctx, children, re.split(r"[\\/]", fname)[-1] or "medien", bytes(b[off:off + n]),
                              "FBX: eingebettete Textur")
    info["names"] = names
    _fbx_emit(r, info)


def _fbx_ascii(f: FileInput, r: AnalyzerResult) -> None:
    text = bytes(f.data[:MAX_PARSE]).decode("utf-8", "replace")
    m = re.match(r"\s*; FBX ([\d.]+) project file", text)
    r.add(G, "Format", f"FBX {m.group(1) if m else ''} (Text)".replace("  ", " "))
    for ln in re.findall(r"^;\s*(.+)$", text[:4000], re.M)[1:6]:
        if not ln.startswith(("Copyright", "All rights", "-")):
            _software(r, ln, group=G_MORE) or r.add(G_MORE, "Kommentar im Kopf", ln[:200], risk=RISK_INFO)
    info: dict = {"props": {}, "meta": {}, "counts": {}, "names": {}, "textures": []}
    if m := re.search(r'^\s*Creator:\s*"([^"]*)"', text, re.M):
        info["creator"] = m.group(1)
    if m := re.search(r'^\s*CreationTime:\s*"([^"]*)"', text, re.M):
        info["created"] = m.group(1)
    # FBX 7: P mit fünf Werten; FBX 6: Property mit vier
    for m in re.finditer(r'\b(?:P:\s*"([^"]+)",\s*"[^"]*",\s*"[^"]*",\s*"[^"]*"|'
                         r'Property:\s*"([^"]+)",\s*"[^"]*",\s*"[^"]*"),\s*"([^"]*)"', text):
        if (key := m.group(1) or m.group(2)) in _FBX_PROPS:
            info["props"][key] = m.group(3)
    if m := re.search(r'"UnitScaleFactor",\s*"[^"]*",\s*"[^"]*",\s*"[^"]*",\s*"?([\d.eE+-]+)', text):
        info["unit"] = _fbx_unit(m.group(1))
    for m in re.finditer(r'^\s*(Title|Subject|Author|Keywords|Revision|Comment):\s*"([^"]*)"', text, re.M):
        info["meta"][m.group(1)] = m.group(2)
    for kind, label in _FBX_COUNT.items():
        found = re.findall(rf'^\s*{kind}:\s*(?:\d+,\s*)?"([^"]*)"', text, re.M)
        if found:
            info["counts"][label] = len(found)
            if kind in ("Model", "Material", "AnimationStack"):
                info["names"][label] = [_fbx_name(x) for x in found]
    info["textures"] = list(dict.fromkeys(re.findall(r'^\s*(?:Relative)?File[Nn]ame:\s*"([^"]+)"', text, re.M)))
    _fbx_emit(r, info)


# --- Blender ----------------------------------------------------------------------------------------------------------

_BLEND_IDS = {"OB": "Objekte", "ME": "Netze", "MA": "Materialien", "IM": "Bilder", "SC": "Szenen", "CA": "Kameras",
              "LA": "Lichter", "GR": "Sammlungen", "TX": "Texte", "VF": "Schriften", "SO": "Klänge", "MC": "Filmclips",
              "NT": "Knotengruppen", "AC": "Aktionen", "WO": "Welten", "LI": "verknüpfte Dateien",
              "CF": "Cache-Dateien",
              "CU": "Kurven", "AR": "Armaturen", "BR": "Pinsel", "GD": "Grease Pencil", "PA": "Partikel",
              "TE": "Texturen", "WS": "Arbeitsbereiche"}
_BLEND_PATH_IDS = {"IM": "Bilddatei", "LI": "Verknüpfte .blend-Datei", "VF": "Schriftdatei", "SO": "Klangdatei",
                   "MC": "Filmclip", "CF": "Cache-Datei"}
_BLEND_NAMES = ("OB", "MA", "SC", "CA", "LA", "GR", "TX", "IM", "AC")
_C_PATH = re.compile(rb"(?://|[A-Za-z]:[\\/]|/)[^\x00-\x1f]{2,1022}(?=\x00)")


def _blend(f: FileInput, ctx: Context, r: AnalyzerResult, children: list) -> None:
    # Komprimierte .blend (gzip, ab Blender 3.0 zstd) erkennt detect als gzip/zstd; entpackt landet sie wieder hier
    b = f.data
    if b[7:9].isdigit():  # neues Kopfformat ab Blender 5.0: „BLENDER17-01v0500“
        hsize = int(b[7:9])
        ptr, little, ver = 8, b[12:13] == b"v", b[13:hsize].decode("ascii", "replace")
        large = True
    else:
        hsize = 12
        ptr = 8 if b[7:8] == b"-" else 4
        little = b[8:9] == b"v"
        ver = b[9:12].decode("ascii", "replace")
        large = False
    e = "<" if little else ">"
    ver_txt = f"{int(ver[:-2])}.{int(ver[-2:])}" if ver.isdigit() and len(ver) >= 3 else ver
    r.add(G, "Format", "Blender-Datei")
    r.add(G, "Erstellt mit", f"Blender {ver_txt}", risk=RISK_INFO, cat=CAT_SOFTWARE,
          note="Fassung, mit der zuletzt gespeichert wurde")
    r.add(G_MORE, "Aufbau", f"{ptr * 8}-Bit-Zeiger, {'Little' if little else 'Big'} Endian"
          + (" (Kopfformat ab Blender 5)" if large else ""),
          note="32 Bit bzw. Big Endian deuten auf sehr alte Rechner/Programme hin")
    pos = hsize
    counts: dict[str, int] = {}
    names: dict[str, list[str]] = {}
    n_blocks = 0
    ln_b = len(b)
    ended = False
    texts: list[tuple[str, list[str]]] = []  # Textblöcke: Zeilen stehen in den DATA-Blöcken nach dem TX-Block
    cur_tx = False
    while pos + 16 < ln_b and n_blocks < 2_000_000:
        code = bytes(b[pos:pos + 4])
        if large:
            _sdna, _old, ln, _nr = struct.unpack(e + "iQqq", b[pos + 4:pos + 32])
            data_pos = pos + 32
        else:
            (ln,) = struct.unpack(e + "i", b[pos + 4:pos + 8])
            data_pos = pos + 8 + ptr + 8
        if ln < 0 or data_pos + ln > ln_b:
            break
        n_blocks += 1
        if code == b"ENDB":
            ended = True
            break
        cid = code[:2].decode("latin-1")
        if code[2:4] == b"\x00\x00" and cid.isalpha() and cid.isupper():
            counts[cid] = counts.get(cid, 0) + 1
            head = bytes(b[data_pos:data_pos + min(ln, 400)])
            m = re.search(re.escape(code[:2]) + rb"([\x20-\x7e\x80-\xff]{1,63})\x00", head)
            if m and cid in _BLEND_NAMES:
                names.setdefault(cid, []).append(m.group(1).decode("utf-8", "replace"))
            cur_tx = cid == "TX" and len(texts) < 10
            if cur_tx:
                texts.append((m.group(1).decode("utf-8", "replace") if m else "?", []))
            if cid in _BLEND_PATH_IDS:
                block = bytes(b[data_pos:data_pos + min(ln, 8192)])
                for pm in _C_PATH.finditer(block):
                    p = pm.group(0).decode("utf-8", "replace")
                    if "." in p.rsplit("/", 1)[-1].rsplit("\\", 1)[-1] or cid == "LI":
                        _ref(r, _BLEND_PATH_IDS[cid], p, "„//“ am Anfang = relativ zur .blend-Datei")
        elif code == b"DATA" and texts and cur_tx and 1 < ln <= 1 << 16:
            line = bytes(b[data_pos:data_pos + ln])
            if line.endswith(b"\x00") and b"\x00" not in line[:-1]:
                try:
                    txt = line[:-1].decode("utf-8")
                except UnicodeDecodeError:
                    txt = ""
                if txt and not re.search(r"[\x00-\x08\x0b-\x1f]", txt) and sum(map(len, texts[-1][1])) < 4000:
                    texts[-1][1].append(txt)
        elif code == b"GLOB":
            _blend_glob(r, bytes(b[data_pos:data_pos + ln]), ptr, e)
        elif code == b"TEST" and ln > 8:
            _blend_thumb(f, ctx, r, children, bytes(b[data_pos:data_pos + ln]), e)
        pos = data_pos + ln
    if not ended and n_blocks < 2_000_000:
        r.add(G, "Hinweis", "Ende-Block (ENDB) fehlt – Datei abgeschnitten oder beschädigt?")
    parts = [f"{fmt.num(n)} {_BLEND_IDS.get(k, k)}" for k, n in sorted(counts.items(), key=lambda x: -x[1])
             if k in _BLEND_IDS]
    if parts:
        r.add(G, "Inhalt", ", ".join(parts[:14]))
    for cid in _BLEND_NAMES:
        _names(r, _BLEND_IDS[cid], names.get(cid, []))
    if counts.get("TX"):
        r.add(G, "Texte in der Datei", fmt.num(counts["TX"]), risk=RISK_INFO, cat=CAT_TEXT,
              note="Textblöcke im Blender-Texteditor (Notizen, Skripte)")
    for name, lines in texts:
        if lines:
            r.add(G_NAMES, f"Inhalt von Text „{name[:60]}“", "\n".join(lines)[:1500], risk=RISK_WARN, cat=CAT_TEXT,
                  note="Textblock aus dem Blender-Texteditor: Notizen oder Skripte, oft mit Namen und Pfaden")


def _blend_glob(r: AnalyzerResult, g: bytes, ptr: int, e: str) -> None:
    off = 16 + 4 * ptr + 8  # subvstr…Füllbytes, 4 Zeiger, fileflags, globalf
    try:
        sub = struct.unpack(e + "h", g[4:6])[0]
        r.add(G_MORE, "Datei-Unterversion", str(sub))
        ts = struct.unpack(e + "Q", g[off:off + 8])[0]
        bh = g[off + 8:off + 24].split(b"\x00")[0].decode("ascii")
        if re.fullmatch(r"[0-9a-f]{6,16}", bh):
            when = ""
            if 1_000_000_000 < ts < 4_000_000_000:
                when = f" vom {dt.datetime.fromtimestamp(ts, dt.UTC):%d.%m.%Y %H:%M} UTC"
            r.add(G, "Blender-Build", f"{bh}{when}", risk=RISK_INFO, cat=CAT_SOFTWARE,
                  note="Git-Stand des Programms, mit dem zuletzt gespeichert wurde")
        path = g[off + 24:off + 24 + 1024].split(b"\x00")[0].decode("utf-8", "replace")
    except (struct.error, UnicodeDecodeError):
        path = ""
    if not path or not _PATHLIKE.match(path):
        m = _C_PATH.search(g)
        path = m.group(0).decode("utf-8", "replace") if m else ""
    if path:
        add_path(r, G, "Gespeichert unter", path, "vollständiger Pfad der .blend-Datei beim letzten Speichern")


def _blend_thumb(f: FileInput, ctx: Context, r: AnalyzerResult, children: list, d: bytes, e: str) -> None:
    w, h = struct.unpack(e + "ii", d[:8])
    if not (0 < w <= 1024 and 0 < h <= 1024) or 8 + w * h * 4 > len(d):
        return
    try:
        from PIL import Image

        img = Image.frombytes("RGBA", (w, h), d[8:8 + w * h * 4]).transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        out = io.BytesIO()
        img.save(out, "PNG")
    except (ImportError, ValueError, OSError):
        return
    r.add(G, "Vorschaubild", f"{w} × {h} (als eingebettete Datei untersucht)", risk=RISK_INFO,
          note="zeigt die Szene beim letzten Speichern")
    add_child(f, ctx, children, "blend_vorschau.png", out.getvalue(), "Blender: Vorschaubild")


# --- DXF/DWG ----------------------------------------------------------------------------------------------------------

_ACAD = {"AC1001": "R2.5", "AC1002": "R2.6", "AC1003": "R9", "AC1004": "R10", "AC1006": "R10", "AC1009": "R11/R12",
         "AC1012": "R13", "AC1014": "R14", "AC1015": "2000", "AC1018": "2004",
         "AC1021": "2007", "AC1024": "2010", "AC1027": "2013", "AC1032": "2018", "AC1035": "2025"}
_INSUNITS = {"0": "ohne Einheit", "1": "Zoll", "2": "Fuß", "4": "Millimeter", "5": "Zentimeter", "6": "Meter",
             "14": "Dezimeter"}


def _julian(v: str) -> dt.datetime | None:
    try:
        jd = float(v)
    except ValueError:
        return None
    if jd < 2_000_000:
        return None
    try:
        # AutoCAD zählt ab Mitternacht (2451545,0 = 1.1.2000 0:00), nicht ab Mittag wie die Astronomie
        return dt.datetime(1970, 1, 1) + dt.timedelta(days=jd - 2440588)
    except OverflowError:
        return None


def _dxf_codepage(raw: bytes) -> str:
    """Zeichensatz für DXF vor AutoCAD 2007 (danach UTF-8): aus $DWGCODEPAGE, sonst Windows-1252."""
    m = re.search(rb"\$DWGCODEPAGE(?:\s*[\r\n]\s*3\s*[\r\n]|\x00\x03\x00?)ANSI_(\d{3,4})", raw[:65536])
    enc = f"cp{m.group(1).decode()}" if m else "cp1252"
    try:
        "".encode(enc)
    except LookupError:
        enc = "cp1252"
    return enc


def _dxf_str(b: bytes, enc: str) -> str:
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return b.decode(enc, "replace")


def _dxf_type(code: int) -> str:
    """Werttyp im binären DXF nach Gruppencode (DXF-Referenz, „Group Code Value Types“)."""
    for lo, hi, t in ((10, 59, "d"), (60, 79, "h"), (90, 99, "i"), (110, 149, "d"), (160, 169, "q"),
                      (170, 179, "h"), (210, 239, "d"), (270, 289, "h"), (290, 299, "B"), (310, 319, "b"),
                      (370, 389, "h"), (400, 409, "h"), (420, 429, "i"), (440, 459, "i"), (460, 469, "d"),
                      (1004, 1004, "b"), (1010, 1059, "d"), (1060, 1070, "h"), (1071, 1071, "i")):
        if lo <= code <= hi:
            return t
    return "s"


def _dxf_binary_pairs(raw: bytes) -> tuple[list[tuple[str, str]], bool]:
    """Binäres DXF in (Gruppencode, Wert)-Paare wie beim Text-DXF; zweiter Wert: vollständig gelesen."""
    enc = _dxf_codepage(raw)
    short = raw[23:30] == b"SECTION"  # R12: Gruppencode 1 Byte (255 = es folgen 2 Byte), sonst 2 Byte
    pos, out = 22, []
    try:
        while pos < len(raw):
            if short:
                code = raw[pos]
                pos += 1
                if code == 255:
                    code = struct.unpack_from("<h", raw, pos)[0]
                    pos += 2
            else:
                code = struct.unpack_from("<h", raw, pos)[0]
                pos += 2
            t = _dxf_type(code)
            if t == "s":
                end = raw.index(b"\x00", pos)
                val = _dxf_str(raw[pos:end], enc)
                pos = end + 1
            elif t == "b":
                val = raw[pos + 1:pos + 1 + raw[pos]].hex()
                pos += 1 + raw[pos]
            else:
                val = struct.unpack_from("<" + t, raw, pos)[0]
                pos += struct.calcsize(t)
            out.append((str(code), repr(val) if isinstance(val, float) else str(val)))
            if code == 0 and val == "EOF":
                return out, True
    except (ValueError, struct.error, IndexError):
        return out, False
    return out, False


def _dxf(f: FileInput, r: AnalyzerResult) -> None:
    raw = bytes(f.data[:MAX_PARSE])
    binary = raw.startswith(b"AutoCAD Binary DXF")
    if binary:
        pairs, complete = _dxf_binary_pairs(raw)
    else:
        text = _dxf_str(raw, _dxf_codepage(raw))
        lines = text.replace("\r\n", "\n").split("\n")
        pairs = [(lines[i].strip(), lines[i + 1].rstrip("\r")) for i in range(0, len(lines) - 1, 2)]
    hdr: dict[str, str] = {}
    var = None
    section = ""
    entities: dict[str, int] = {}
    layers, blocks_x, images, apps = [], [], [], []
    comments = []
    prev0 = ""
    cur_obj = ""
    for code, val in pairs:
        if code == "999":
            comments.append(val.strip())
            continue
        if code == "0":
            prev0 = val.strip()
            if prev0 == "SECTION":
                section = ""
            cur_obj = prev0
            if section == "ENTITIES" and prev0 not in ("ENDSEC", "EOF", "SEQEND"):
                entities[prev0] = entities.get(prev0, 0) + 1
            continue
        if code == "2" and prev0 == "SECTION":
            section = val.strip()
            prev0 = ""  # sonst gälten Werte mit Code 2 im Kopf ($DIMSTYLE …) als neuer Abschnitt
            continue
        if section == "HEADER":
            if code == "9":
                var = val.strip()
            elif var and var not in hdr:
                hdr[var] = val.strip()
        elif section == "TABLES" and code == "2":
            if cur_obj == "LAYER":
                layers.append(val.strip())
            elif cur_obj == "APPID":
                apps.append(val.strip())
        elif section == "BLOCKS" and cur_obj == "BLOCK" and code == "1" and val.strip():
            blocks_x.append(val.strip())
        elif section == "OBJECTS" and cur_obj == "IMAGEDEF" and code == "1":
            images.append(val.strip())
    acad = hdr.get("$ACADVER", "")
    kind = "binär" if binary else "Text"
    r.add(G, "Format", f"DXF ({kind}), AutoCAD {_ACAD.get(acad, acad)} ({acad})" if acad else
          f"DXF ({kind}), ohne Versionsangabe (einfacher R12-Stil)")
    if binary and not complete:
        r.add(G, "Hinweis", "binäres DXF endet vorzeitig oder ist beschädigt – nur teilweise gelesen")
    elif not binary and f.size <= MAX_PARSE and not any(c == "0" and v.strip() == "EOF" for c, v in pairs[-3:]):
        r.add(G, "Hinweis", "Ende-Markierung (EOF) fehlt – Datei abgeschnitten?")
    for c in comments[:5]:
        _software(r, c) or r.add(G, "Kommentar", c[:200], risk=RISK_INFO, cat=CAT_TEXT)
    if hdr.get("$LASTSAVEDBY"):
        r.add(G, "Zuletzt gespeichert von", hdr["$LASTSAVEDBY"], risk=RISK_WARN, cat=CAT_PERSON,
              note="Benutzername des Rechners beim letzten Speichern")
    local_c, utc_c = _julian(hdr.get("$TDCREATE", "")), _julian(hdr.get("$TDUCREATE", ""))
    local_u, utc_u = _julian(hdr.get("$TDUPDATE", "")), _julian(hdr.get("$TDUUPDATE", ""))
    if local_c:
        r.add(G, "Erstellt", f"{local_c:%d.%m.%Y %H:%M:%S} (Ortszeit)", risk=RISK_INFO, cat=CAT_TIME)
    if local_u:
        r.add(G, "Zuletzt gespeichert", f"{local_u:%d.%m.%Y %H:%M:%S} (Ortszeit)", risk=RISK_INFO, cat=CAT_TIME)
    for loc, utc in ((local_u, utc_u), (local_c, utc_c)):
        if loc and utc:
            mins = round((loc - utc).total_seconds() / 900) * 15
            if abs(mins) <= 14 * 60:
                sign = "+" if mins >= 0 else "-"
                r.add(G, "Zeitzone", f"UTC{sign}{abs(mins) // 60:02d}:{abs(mins) % 60:02d}", risk=RISK_INFO,
                      cat=CAT_TIME, note="aus dem Unterschied zwischen Ortszeit und UTC in der Datei")
                break
    try:
        edit = float(hdr.get("$TDINDWG", ""))
        if edit > 0:
            r.add(G, "Gesamte Bearbeitungszeit", fmt.duration(edit * 86400), risk=RISK_INFO, cat=CAT_TIME,
                  note="Zeit, die die Zeichnung insgesamt geöffnet war")
    except ValueError:
        pass
    for key, label, cat in (("$FINGERPRINTGUID", "Kennung der Zeichnung", CAT_LINK_ID),
                            ("$VERSIONGUID", "Kennung dieser Fassung", CAT_LINK_ID)):
        if hdr.get(key):
            r.add(G_MORE, label, hdr[key], risk=RISK_INFO, cat=cat,
                  note="bleibt bei Kopien gleich und verbindet sie" if key == "$FINGERPRINTGUID" else
                  "ändert sich bei jedem Speichern")
    for key, label in (("$PROJECTNAME", "Projektname"), ("$HYPERLINKBASE", "Basisadresse für Links"),
                       ("$MENU", "Menüdatei"), ("$STYLESHEET", "Plotstil")):
        if hdr.get(key) and hdr[key] not in (".", "acad"):
            if _PATHLIKE.match(hdr[key]):
                _ref(r, label, hdr[key])
            else:
                r.add(G_MORE, label, hdr[key][:300], risk=RISK_INFO, cat=CAT_TEXT)
    if hdr.get("$DWGCODEPAGE"):
        r.add(G_MORE, "Zeichensatz", hdr["$DWGCODEPAGE"], note="hängt von der Sprache des Systems ab")
    if hdr.get("$INSUNITS"):
        r.add(G_MORE, "Einheit", _INSUNITS.get(hdr["$INSUNITS"], hdr["$INSUNITS"]))
    if entities:
        total = sum(entities.values())
        top = ", ".join(f"{fmt.num(n)} {k}" for k, n in sorted(entities.items(), key=lambda x: -x[1])[:8])
        r.add(G, "Inhalt", f"{fmt.num(total)} Elemente ({top})")
    _names(r, "Ebenen (Layer)", layers)
    _names(r, "Registrierte Programme (APPID)", [a for a in apps if a.upper() != "ACAD"])
    for x in blocks_x:
        _ref(r, "Externe Referenz (Xref)", x)
    for x in images:
        _ref(r, "Bilddatei", x)


def _dwg(f: FileInput, r: AnalyzerResult) -> None:
    code = bytes(f.data[:6]).decode("ascii", "replace")
    r.add(G, "Format", f"DWG, AutoCAD {_ACAD.get(code, '?')} ({code})")
    if f.size > 0x14:
        maint = f.data[0x0B]
        r.add(G_MORE, "Wartungsversion", str(maint))
    if f.exif is not None:
        r.add(G, "Hinweis", "Autor, „zuletzt gespeichert von“, Zeiten und Bearbeitungszeit stehen unter ExifTool")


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


# --- STEP -------------------------------------------------------------------------------------------------------------

def _step_str(s: str) -> str:
    s = s.replace("''", "'")
    s = re.sub(r"\\X2\\((?:[0-9A-F]{4})+)\\X0\\",
               lambda m: bytes.fromhex(m.group(1)).decode("utf-16-be", "replace"), s)
    s = re.sub(r"\\X4\\((?:[0-9A-F]{8})+)\\X0\\",
               lambda m: bytes.fromhex(m.group(1)).decode("utf-32-be", "replace"), s)
    s = re.sub(r"\\X\\([0-9A-F]{2})", lambda m: bytes.fromhex(m.group(1)).decode("latin-1"), s)
    s = re.sub(r"\\S\\(.)", lambda m: chr(ord(m.group(1)) + 128), s)
    return s.replace("\\\\", "\\")


def _step_args(s: str) -> list:
    """Argumentliste eines STEP-Eintrags: Texte, verschachtelte Listen, sonst Rohtext."""
    out: list = []
    stack = [out]
    i = 0
    while i < len(s):
        c = s[i]
        if c == "'":
            j = i + 1
            while j < len(s):
                if s[j] == "'" and s[j + 1:j + 2] == "'":
                    j += 2
                    continue
                if s[j] == "'":
                    break
                j += 1
            stack[-1].append(_step_str(s[i + 1:j]))
            i = j + 1
            continue
        if c == "(":
            new: list = []
            stack[-1].append(new)
            stack.append(new)
        elif c == ")":
            if len(stack) > 1:
                stack.pop()
        elif c not in ", \r\n\t":
            j = i
            while j < len(s) and s[j] not in ",()":
                j += 1
            stack[-1].append(s[i:j].strip())
            i = j
            continue
        i += 1
    return out[0] if len(out) == 1 and isinstance(out[0], list) else out


# Vorgaben der Exportmodule statt echter Angaben (Open CASCADE/FreeCAD: „Author“, „Open CASCADE“, „Unknown“)
_STEP_DUMMY = {"", "$", "author", "unknown", "none", "open cascade", "organization", "organisation", "anonymous",
               "user", "nobody", "n/a", "na", "-", "default", "authorisation", "authorization", "not specified"}


def _step_real(v) -> bool:
    return isinstance(v, str) and v.strip().lower() not in _STEP_DUMMY


def _step(f: FileInput, r: AnalyzerResult) -> None:
    text = bytes(f.data[:MAX_PARSE]).decode("utf-8", "replace")
    hdr_end = text.find("ENDSEC;")
    head = text[:hdr_end if hdr_end > 0 else 20000]
    schema = m.group(1) if (m := re.search(r"FILE_SCHEMA\s*\(\s*\(\s*'([^']+)'", head)) else ""
    ifc = schema.upper().startswith("IFC")
    r.add(G, "Format", f"IFC (Gebäudemodell, {schema})" if ifc else "STEP (ISO 10303-21)")
    if m := re.search(r"FILE_NAME\s*\((.*?)\)\s*;", head, re.S):
        a = _step_args(m.group(1))
        a += [""] * (7 - len(a))
        if a[0]:
            if _PATHLIKE.match(a[0]):
                add_path(r, G, "Dateiname beim Export", a[0])
            else:
                r.add(G, "Dateiname beim Export", a[0][:300], risk=RISK_INFO, cat=CAT_TEXT)
        if a[1]:
            r.add(G, "Exportiert am", str(a[1]), risk=RISK_INFO, cat=CAT_TIME)
        for label, val in (("Autor", a[2]), ("Organisation", a[3])):
            vals = [v for v in (val if isinstance(val, list) else [val]) if _step_real(v)]
            if vals:
                r.add(G, label, ", ".join(vals)[:300], risk=RISK_WARN, cat=CAT_PERSON)
        if a[4]:
            r.add(G, "Exportmodul", str(a[4])[:200], risk=RISK_INFO, cat=CAT_SOFTWARE)
        if a[5]:
            r.add(G, "Erstellt mit", str(a[5])[:200], risk=RISK_INFO, cat=CAT_SOFTWARE,
                  note="Ursprungssystem (CAD-Programm)")
        if _step_real(a[6]):
            r.add(G, "Freigabe", str(a[6])[:200], risk=RISK_INFO, cat=CAT_PERSON)
    if m := re.search(r"FILE_DESCRIPTION\s*\((.*?)\)\s*;", head, re.S):
        a = _step_args(m.group(1))
        desc = [v for v in (a[0] if a and isinstance(a[0], list) else []) if v]
        if desc:
            r.add(G, "Beschreibung", ", ".join(desc)[:300], risk=RISK_INFO, cat=CAT_TEXT)
    if schema:
        r.add(G_MORE, "Schema", schema)
    body = text[hdr_end:] if hdr_end > 0 else ""
    people = []
    # IFC: IFCPERSON/IFCORGANIZATION haben dieselbe Reihenfolge wie PERSON/ORGANIZATION in STEP
    for m in re.finditer(r"=\s*(?:IFC)?PERSON\s*\((.*?)\)\s*;", body, re.S):
        a = _step_args(m.group(1))
        name = " ".join(x for x in (a[2] if len(a) > 2 else "", a[1] if len(a) > 1 else "") if _step_real(x))
        if name.strip():
            people.append(name.strip())
    for p in dict.fromkeys(people):
        r.add(G, "Person im Modell", p[:200], risk=RISK_WARN, cat=CAT_PERSON)
    orgs = [a[1] for m in re.finditer(r"=\s*(?:IFC)?ORGANIZATION\s*\((.*?)\)\s*;", body, re.S)
            if len(a := _step_args(m.group(1))) > 1 and _step_real(a[1])]
    for o in dict.fromkeys(orgs):
        r.add(G, "Organisation im Modell", o[:200], risk=RISK_WARN, cat=CAT_PERSON)
    products = [a[1] or a[0] for m in re.finditer(r"=\s*PRODUCT\s*\((.*?)\)\s*;", body, re.S)
                if len(a := _step_args(m.group(1))) > 1 and isinstance(a[0], str)]
    _names(r, "Bauteile (PRODUCT)", [p for p in products if isinstance(p, str)])
    if ifc:
        _ifc(r, body)
    r.add(G, "Einträge", fmt.num(len(re.findall(r"^#\d+\s*=", body, re.M))))
    if f.size <= MAX_PARSE and "END-ISO-10303-21" not in text[-200:]:
        r.add(G, "Hinweis", "Ende-Markierung (END-ISO-10303-21) fehlt – Datei abgeschnitten?")


def _ifc_angle(v) -> float | None:
    """IFC-Winkel (Grad, Minuten, Sekunden, Millionstel) → Dezimalgrad."""
    if not isinstance(v, list) or len(v) < 3:
        return None
    try:
        parts = [int(x) for x in v[:4]]
    except ValueError:
        return None
    parts += [0] * (4 - len(parts))
    sign = -1 if any(x < 0 for x in parts) else 1
    d, mi, se, mic = (abs(x) for x in parts)
    return sign * (d + mi / 60 + (se + mic / 1e6) / 3600)


def _ifc(r: AnalyzerResult, body: str) -> None:
    """IFC-Gebäudemodelle: Programm, Adressen, Lage des Grundstücks, Projekt-/Gebäudenamen, Zeiten."""
    def ents(name: str) -> list[list]:
        return [_step_args(m.group(1)) for m in re.finditer(rf"=\s*{name}\s*\((.*?)\)\s*;", body, re.S)][:200]

    made = [str(x.value) for x in r.groups.get(G, []) if x.name == "Erstellt mit"]
    for a in ents("IFCAPPLICATION"):
        if len(a) > 2 and _step_real(a[2]) and not any(str(a[2]) in v for v in made):
            _software(r, f"{a[2]} {a[1] if _step_real(a[1]) else ''}".strip()) or \
                r.add(G, "Erstellt mit", str(a[2])[:200], risk=RISK_INFO, cat=CAT_SOFTWARE)
    addrs = []
    for a in ents("IFCPOSTALADDRESS"):
        lines = [x for x in (a[4] if len(a) > 4 and isinstance(a[4], list) else []) if _step_real(x)]
        rest = [x for x in (a[8] if len(a) > 8 else "", a[6] if len(a) > 6 else "", a[7] if len(a) > 7 else "",
                            a[9] if len(a) > 9 else "") if _step_real(x)]
        if lines or rest:
            addrs.append(", ".join(lines + rest)[:300])
    for adr in dict.fromkeys(addrs):
        r.add(G, "Adresse", adr, risk=RISK_WARN, cat=CAT_PLACE,
              note="Anschrift von Grundstück, Gebäude, Person oder Firma")
    for a in ents("IFCSITE"):
        lat, lon = _ifc_angle(a[9] if len(a) > 9 else None), _ifc_angle(a[10] if len(a) > 10 else None)
        if lat is not None and lon is not None and (lat or lon) and abs(lat) <= 90 and abs(lon) <= 180:
            r.add(G, "Lage des Grundstücks", f"{lat:.6f}, {lon:.6f}", risk=RISK_WARN, cat=CAT_PLACE,
                  note="geografische Breite und Länge aus IFCSITE")
    times = []
    for a in ents("IFCOWNERHISTORY"):
        for i, label in ((7, "Erstellt"), (4, "Zuletzt geändert")):
            try:
                ts = int(a[i]) if len(a) > i and str(a[i]).lstrip("-").isdigit() else 0
            except ValueError:
                ts = 0
            if 0 < ts < 4_000_000_000:
                times.append((label, ts))
    for label, ts in sorted(set(times))[:4]:
        r.add(G, f"{label} (Eigentümerverlauf)", f"{dt.datetime.fromtimestamp(ts, dt.UTC):%d.%m.%Y %H:%M} UTC",
              risk=RISK_INFO, cat=CAT_TIME)
    for ent, label in (("IFCPROJECT", "Projekte"), ("IFCSITE", "Grundstücke"), ("IFCBUILDING", "Gebäude")):
        _names(r, label, [a[2] for a in ents(ent) if len(a) > 2 and _step_real(a[2])])


# --- 3MF --------------------------------------------------------------------------------------------------------------

_3MF_LABELS = {"Title": "Titel", "Description": "Beschreibung", "Copyright": "Urheberrecht", "LicenseTerms": "Lizenz",
               "CreationDate": "Erstellt (date)", "ModificationDate": "Geändert (date)", "Rating": "Altersfreigabe"}
_3MF_NS = {"schemas.bambulab.com": "Bambu Studio", "schemas.slic3r.org": "PrusaSlicer/Slic3r",
           "software.ultimaker.com": "Cura", "schemas.orcaslicer.com": "OrcaSlicer"}


def _3mf(f: FileInput, r: AnalyzerResult) -> None:
    try:
        zf = zipfile.ZipFile(f.path)
    except ZIP_ERRORS:
        return
    with zf:
        names = zf.namelist()
        model = next((n for n in names if n.lower() == "3d/3dmodel.model"), None)
        r.add(G, "Format", "3MF (3D-Druck)")
        if model:
            try:
                with zf.open(model) as fh:
                    head = fh.read(4 << 20).decode("utf-8", "replace")
            except ZIP_ERRORS as e:
                head = ""
                r.add(G, "Hinweis", f"Modell nicht lesbar (beschädigt?): {e}")
            if m := re.search(r"<model\b[^>]*>", head):
                tag = m.group(0)
                if u := re.search(r'unit="(\w+)"', tag):
                    r.add(G_MORE, "Einheit", u.group(1))
                if lang := re.search(r'xml:lang="([\w-]+)"', tag):
                    r.add(G_MORE, "Sprache", lang.group(1), risk=RISK_INFO)
                for ns, app in _3MF_NS.items():
                    if ns in tag:
                        r.add(G, "Slicer (Vermutung)", app, risk=RISK_INFO, cat=CAT_SOFTWARE,
                              note="erkannt am Namensraum")
            for m in re.finditer(r'<metadata\s+name="([^"]+)"[^>]*>(.*?)</metadata>', head, re.S):
                name, val = m.group(1), re.sub(r"<[^>]+>", "", m.group(2)).strip()
                if not val:
                    continue
                name = _3MF_LABELS.get(name, name)
                low = name.lower()
                if "application" in low:
                    r.add(G, "Erstellt mit", val[:200], risk=RISK_INFO, cat=CAT_SOFTWARE)
                elif "3mfversion" in low or "version3mf" in low:
                    r.add(G_MORE, name, val[:50])
                elif "cover" in low or "thumbnail" in low:
                    _ref(r, name, val)
                elif "date" in low:
                    r.add(G, name, val[:100], risk=RISK_INFO, cat=CAT_TIME)
                elif re.search(r"designer|author|user|profile|copyright|owner|creator", low):
                    r.add(G, name, val[:300], risk=RISK_WARN, cat=CAT_PERSON,
                          note="Konto bzw. Name beim Slicer oder Modell-Portal" if "id" in low or "user" in low else "")
                else:
                    r.add(G, name, val[:300], risk=RISK_INFO, cat=CAT_TEXT)
            if not head.strip():
                r.add(G, "Hinweis", "Modelldatei (3D/3dmodel.model) ist leer")
            else:
                r.add(G, "Objekte", fmt.num(len(re.findall(r"<object\b", head))))
                _names(r, "Objekte (Namen)", re.findall(r'<object\b[^>]*\bname="([^"]+)"', head)[:5000])
        for n in names:
            low = n.lower()
            if not (low.startswith("metadata/") and low.endswith((".config", ".ini", ".json", ".txt")) or
                    low.startswith("cura/") and low.endswith(".cfg")):
                continue
            try:
                info = zf.getinfo(n)
                if info.file_size > 8 << 20:
                    continue
                txt = zf.read(n).decode("utf-8", "replace")
            except ZIP_ERRORS:
                continue
            if m := re.search(r"generated by (.+?) on (\d{4}-\d{2}-\d{2}) at ([\d:]+ \w+)", txt):
                r.add(G, "Erstellt mit", f"{m.group(1)} ({n})", risk=RISK_INFO, cat=CAT_SOFTWARE)
                r.add(G, "Exportiert am", f"{m.group(2)} {m.group(3)}", risk=RISK_INFO, cat=CAT_TIME)
            for key in ("printer_model", "printer_settings_id", "print_settings_id", "filament_settings_id"):
                if km := re.search(rf'"?\b{key}"?\s*[=:]\s*(\[[^\]]*\]|"[^"]*"|[^\n\r,]+)', txt):
                    val = ", ".join(x for x in re.findall(r'"([^"]*)"', km.group(1)) if x) \
                        if km.group(1).startswith("[") else km.group(1).strip().strip('"')
                    if val:
                        r.add(G_MORE, f"Einstellung {key}", val[:200], risk=RISK_INFO, cat=CAT_TEXT,
                              note="Drucker- bzw. Profilname aus dem Slicer")
            km = re.search(r"^\[general\][^\[]*?^name\s*=\s*([^\r\n]+)", txt, re.M | re.S)
            if low.startswith("cura/") and km:
                r.add(G_MORE, "Profil (Cura)", km.group(1).strip()[:200], risk=RISK_INFO, cat=CAT_TEXT,
                      note="Drucker- bzw. Profilname aus Cura")
            # PrusaSlicer/Bambu: Pfad der ursprünglich geladenen Datei (STL/OBJ/STEP) je Teil
            for km in re.finditer(r'key="source_file"\s+value="([^"]+)"', txt):
                _ref(r, "Quelldatei (Slicer)", km.group(1).replace("&amp;", "&"),
                     "Datei, die in den Slicer geladen wurde")
            if low.endswith("slice_info.config"):
                _3mf_slice_info(r, txt)
            for km in re.finditer(r'(?:"|\b)(user_id|user_name|designer_user_id|ProfileUserId)"?\s*[=:]\s*"?'
                                  r'([^"\n\r,]+)', txt):
                r.add(G, f"Konto ({km.group(1)})", km.group(2).strip()[:100], risk=RISK_WARN, cat=CAT_PERSON)


def _3mf_slice_info(r: AnalyzerResult, txt: str) -> None:
    """Bambu Studio/OrcaSlicer: Ergebnis des Slicens (Programmfassung, Drucker, Druckzeit, Filament)."""
    if m := re.search(r'key="X-BBL-Client-Version"\s+value="([^"]+)"', txt):
        r.add(G_MORE, "Slicer-Fassung beim Slicen", m.group(1), risk=RISK_INFO, cat=CAT_SOFTWARE)
    vals = dict(re.findall(r'<metadata key="(\w+)" value="([^"]*)"', txt))
    if vals.get("printer_model_id"):
        r.add(G_MORE, "Druckermodell (Kennung)", vals["printer_model_id"],
              note="z. B. C11 = P1P, C12 = P1S, BL-P001 = X1C")
    if vals.get("prediction", "").isdigit():
        r.add(G_MORE, "Druckzeit (geschätzt)", fmt.duration(int(vals["prediction"])))
    if vals.get("weight"):
        r.add(G_MORE, "Filament", f"{vals['weight']} g")
    _names(r, "Objekte beim Slicen", re.findall(r'<object\b[^>]*\bname="([^"]+)"', txt)[:500])


# --- COLLADA ----------------------------------------------------------------------------------------------------------

def _dae(f: FileInput, r: AnalyzerResult) -> None:
    root = parse_xml(bytes(f.data[:64 << 20]))
    r.add(G, "Format", "COLLADA" + (f" {attr(root, 'version')}" if root is not None and attr(root, "version") else ""))
    if root is None:
        r.add(G, "Hinweis", "XML zu groß oder nicht lesbar")
        return
    asset = next((el for el in root if local(el.tag) == "asset"), None)
    if asset is not None:
        for el in asset.iter():
            tag = local(el.tag)
            val = text_of(el, 500) if len(el) == 0 else ""
            if not val:
                if tag == "unit" and attr(el, "name"):
                    r.add(G_MORE, "Einheit", f"{attr(el, 'name')} ({attr(el, 'meter')} m)")
                continue
            if tag in ("author", "author_email"):
                r.add(G, "Autor" if tag == "author" else "E-Mail des Autors", val, risk=RISK_WARN, cat=CAT_PERSON)
            elif tag == "author_website":
                r.add(G, "Webseite des Autors", val, risk=RISK_WARN, cat=CAT_PERSON)
            elif tag == "authoring_tool":
                r.add(G, "Erstellt mit", val, risk=RISK_INFO, cat=CAT_SOFTWARE)
            elif tag == "source_data":
                _ref(r, "Quelldatei", val, "Datei, aus der exportiert wurde")
            elif tag in ("created", "modified"):
                r.add(G, "Erstellt" if tag == "created" else "Geändert", fmt.date(val), risk=RISK_INFO, cat=CAT_TIME)
            elif tag in ("comments", "copyright", "title", "subject", "keywords", "revision"):
                r.add(G, {"comments": "Kommentar", "copyright": "Urheberrecht", "title": "Titel", "subject": "Thema",
                          "keywords": "Schlagwörter", "revision": "Revision"}[tag], val[:300],
                      risk=RISK_WARN if tag in ("comments", "copyright") else RISK_INFO, cat=CAT_TEXT)
            elif tag == "up_axis":
                r.add(G_MORE, "Hochachse", val)
    for el in root.iter():
        if local(el.tag) == "init_from" and el.text and "." in el.text and len(el) == 0:
            _ref(r, "Bilddatei", el.text.strip())
    for tag, label in (("node", "Knoten"), ("geometry", "Netze"), ("material", "Materialien")):
        _names(r, label, [attr(el, "name") or attr(el, "id") or "" for el in root.iter()
                          if local(el.tag) == tag][:5000])


# --- Analyzer ---------------------------------------------------------------------------------------------------------

class ModelDetails:
    name = "3D/CAD"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind in KINDS and 0 < f.size <= MAX_FILE

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        children: list = []
        k = f.kind.kind
        try:
            if k == "stl":
                _stl(f, r)
            elif k == "obj3d":
                _obj(f, r)
            elif k == "mtl":
                _mtl(f, r)
            elif k in ("gltf", "glb"):
                _gltf(f, ctx, r, children)
            elif k == "fbx":
                if bytes(f.data[:18]) == b"Kaydara FBX Binary":
                    _fbx_binary(f, ctx, r, children)
                else:
                    _fbx_ascii(f, r)
            elif k == "blend":
                _blend(f, ctx, r, children)
            elif k == "dxf":
                _dxf(f, r)
            elif k == "dwg":
                _dwg(f, r)
            elif k == "ply":
                _ply(f, r)
            elif k == "step":
                _step(f, r)
            elif k == "3mf":
                _3mf(f, r)
            elif k == "dae":
                _dae(f, r)
        except (struct.error, IndexError, ValueError) as e:
            r.add(G, "Fehler", f"Datei endet vorzeitig oder ist beschädigt ({type(e).__name__})")
        r.children = children
        if any(x.cat == "Pfad" for x in r.groups.get(G_PATHS, []) + r.groups.get(G, [])):
            r.warnings.append("Pfade vom Rechner des Erstellers in der 3D/CAD-Datei")
        return r
