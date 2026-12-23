"""Szenen: glTF/GLB, FBX, Blender (Teil von ``model3d.py``)."""

from __future__ import annotations

import base64
import datetime as dt
import io
import json
import re
import struct
from urllib.parse import unquote

from .. import fmt
from ..base import Context, FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from ..sensitive import CAT_LINK_ID, CAT_PERSON, CAT_SOFTWARE, CAT_TEXT, CAT_TIME
from .docutil import EMAIL_RE, add_child, add_path
from .model3d_base import _PATHLIKE, _SCAN_APPS, G, G_MORE, G_NAMES, MAX_PARSE, _names, _ref, _software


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
                r.unread(G, [name + ext])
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
    except (ImportError, ValueError, OSError):  # Größe ist oben geprüft; ohne Pillow gibt es nirgends Vorschaubilder
        return
    r.add(G, "Vorschaubild", f"{w} × {h} (als eingebettete Datei untersucht)", risk=RISK_INFO,
          note="zeigt die Szene beim letzten Speichern")
    add_child(f, ctx, children, "blend_vorschau.png", out.getvalue(), "Blender: Vorschaubild")
