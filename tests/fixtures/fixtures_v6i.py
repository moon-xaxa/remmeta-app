"""Testdateien für V6i (3D/CAD). Nur ausgedachte Werte (RMCANARY), keine echten Personen."""

from __future__ import annotations

import base64
import io
import json
import struct
import zipfile

USERPATH = "C:\\Users\\RMCANARY_USER\\Projekte\\haus"


def png_bytes(color=(200, 30, 30, 255), size=(4, 4)) -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGBA", size, color).save(out, "PNG")
    return out.getvalue()


def stl_binary(header: bytes = b"Exported from Blender-3.6.2 RMCANARY") -> bytes:
    tris = [(0, 0, 0, 0, 0, 0, 10, 0, 0, 0, 20, 0, 0), (0, 0, 0, 0, 0, 5, 10, 0, 5, 0, 20, 5, 0x8001)]
    body = b"".join(struct.pack("<12fH", *t) for t in tris)
    return header.ljust(80, b"\x00") + struct.pack("<I", len(tris)) + body


def stl_ascii() -> str:
    return ("solid RMCANARY_Teil\n facet normal 0 0 1\n  outer loop\n   vertex 0 0 0\n   vertex 10 0 0\n"
            "   vertex 0 20 0\n  endloop\n endfacet\nendsolid RMCANARY_Teil\n")


def obj_and_mtl() -> tuple[str, str]:
    obj = ("# Blender v2.93.1 OBJ File: 'RMCANARY_haus.blend'\n# www.blender.org\nmtllib haus.mtl\no Wohnzimmer\n"
           "v 0 0 0\nv 1 0 0\nv 0 1 0\nvt 0 0\nvn 0 0 1\nusemtl Wand\nf 1/1/1 2/1/1 3/1/1\n")
    mtl = (f"# Blender MTL File: 'RMCANARY_haus.blend'\nnewmtl Wand\nKd 0.8 0.8 0.8\n"
           f"map_Kd -bm 1.0 {USERPATH}\\tapete.jpg\nnewmtl Boden\nmap_Bump textures/boden.png\n")
    return obj, mtl


def gltf_doc(images: list[dict]) -> dict:
    return {"asset": {"version": "2.0", "generator": "Khronos glTF Blender I/O v3.6.27", "copyright": "RMCANARY_AUTOR",
                      "extras": {"author": "RMCANARY_SKETCHFAB", "source": "https://sketchfab.example/rmcanary"}},
            "extensionsUsed": ["KHR_materials_specular"],
            "scenes": [{"name": "Szene", "nodes": [0]}], "nodes": [{"name": "RMCANARY_Wohnung", "mesh": 0}],
            "meshes": [{"name": "Grundriss", "primitives": []}], "materials": [{"name": "Putz"}],
            "images": images}


def gltf_text() -> str:
    data = "data:image/png;base64," + base64.b64encode(png_bytes()).decode()
    return json.dumps(gltf_doc([{"uri": data, "name": "eingebettet"},
                                {"uri": "file:///C:/Users/RMCANARY_USER/Bilder/foto.jpg"}]))


def glb() -> bytes:
    png = png_bytes((0, 0, 255, 255))
    doc = gltf_doc([{"bufferView": 0, "mimeType": "image/png", "name": "textur"}])
    doc["bufferViews"] = [{"buffer": 0, "byteOffset": 0, "byteLength": len(png)}]
    doc["buffers"] = [{"byteLength": len(png)}]
    js = json.dumps(doc).encode()
    js += b" " * (-len(js) % 4)
    binc = png + b"\x00" * (-len(png) % 4)
    body = struct.pack("<I4s", len(js), b"JSON") + js + struct.pack("<I4s", len(binc), b"BIN\x00") + binc
    return struct.pack("<4sII", b"glTF", 2, 12 + len(body)) + body


# --- FBX (binär, Version 7400) ----------------------------------------------------------------------------------------

def _fbx_prop(v) -> bytes:
    if isinstance(v, bytes):
        return b"R" + struct.pack("<I", len(v)) + v
    if isinstance(v, str):
        b = v.encode()
        return b"S" + struct.pack("<I", len(b)) + b
    if isinstance(v, float):
        return b"D" + struct.pack("<d", v)
    return b"I" + struct.pack("<i", v)


def _fbx_node(name: str, props: list, children: list, offset: int) -> bytes:
    pb = b"".join(_fbx_prop(p) for p in props)
    nb = name.encode()
    start = offset + 13 + len(nb) + len(pb)
    kids = b""
    for c in children:
        kids += c(start + len(kids))
    if children:
        kids += b"\x00" * 13
    end = start + len(kids)
    return struct.pack("<IIIB", end, len(props), len(pb), len(nb)) + nb + pb + kids


def _n(name: str, props: list, children: list | None = None):
    return lambda off: _fbx_node(name, props, children or [], off)


def fbx_binary() -> bytes:
    p70 = [_n("P", ["DocumentUrl", "KString", "Url", "", f"{USERPATH}\\RMCANARY.fbx"]),
           _n("P", ["Original|ApplicationName", "KString", "", "", "Maya"]),
           _n("P", ["Original|ApplicationVersion", "KString", "", "", "2024"]),
           _n("P", ["LastSaved|DateTime_GMT", "DateTime", "", "", "05/06/2024 07:08:09.000"])]
    header = _n("FBXHeaderExtension", [], [
        _n("FBXHeaderVersion", [1003]), _n("FBXVersion", [7400]),
        _n("CreationTimeStamp", [], [_n("Version", [1000]), _n("Year", [2024]), _n("Month", [5]), _n("Day", [6]),
                                     _n("Hour", [7]), _n("Minute", [8]), _n("Second", [9]), _n("Millisecond", [0])]),
        _n("Creator", ["FBX SDK/FBX Plugins version 2020.3.4"]),
        _n("SceneInfo", ["GlobalInfo\x00\x01SceneInfo", "UserData"], [
            _n("MetaData", [], [_n("Version", [100]), _n("Title", ["RMCANARY Titel"]),
                                _n("Author", ["RMCANARY_AUTHOR"])]),
            _n("Properties70", [], p70)])])
    objects = _n("Objects", [], [
        _n("Model", [1, "RMCANARY_Stuhl\x00\x01Model", "Mesh"]),
        _n("Texture", [2, "holz\x00\x01Texture", ""], [_n("FileName", [f"{USERPATH}\\holz.png"]),
                                                      _n("RelativeFilename", ["holz.png"])]),
        _n("Video", [3, "holz\x00\x01Video", "Clip"], [_n("RelativeFilename", ["holz.png"]),
                                                     _n("Content", [png_bytes()])])])
    nodes = [header, _n("FileId", [b"\x01" * 16]), _n("CreationTime", ["2024-05-06 07:08:09:000"]),
             _n("Creator", ["FBX SDK/FBX Plugins version 2020.3.4"]), objects]
    out = b"Kaydara FBX Binary  \x00\x1a\x00" + struct.pack("<I", 7400)
    for n in nodes:
        out += n(len(out))
    return out + b"\x00" * 13 + b"\x00" * 160


# --- Blender (alter Kopf, 64 Bit, Little Endian) ----------------------------------------------------------------------

def _bblock(code: bytes, data: bytes) -> bytes:
    return code.ljust(4, b"\x00") + struct.pack("<iQii", len(data), 0x1000, 0, 1) + data


def blend() -> bytes:
    glob = bytearray(16 + 4 * 8 + 8 + 8 + 16 + 1024)
    glob[0:4] = b"0001"
    struct.pack_into("<h", glob, 4, 3)
    struct.pack_into("<Q", glob, 56, 1_700_000_000)
    glob[64:76] = b"a1b2c3d4e5f6"
    path = f"{USERPATH}\\RMCANARY_szene.blend".encode()
    glob[80:80 + len(path)] = path
    w = h = 2
    thumb = struct.pack("<ii", w, h) + bytes([255, 0, 0, 255] * (w * h))
    ob = b"\x00" * 32 + b"OBRMCANARY_Wuerfel\x00" + b"\x00" * 40
    im = b"\x00" * 32 + b"IMtapete.jpg\x00" + b"\x00" * 60 + f"{USERPATH}\\tapete.jpg".encode() + b"\x00" * 8
    li = b"\x00" * 32 + b"LIbib\x00" + b"\x00" * 20 + b"//bibliothek/moebel.blend\x00"
    return (b"BLENDER-v306" + _bblock(b"REND", b"\x00" * 72) + _bblock(b"TEST", thumb) + _bblock(b"GLOB", bytes(glob))
            + _bblock(b"OB", ob) + _bblock(b"IM", im) + _bblock(b"LI", li) + _bblock(b"DNA1", b"SDNA")
            + _bblock(b"ENDB", b""))


def dxf() -> str:
    pairs = [("999", "dxfrw 0.6.3"), ("0", "SECTION"), ("2", "HEADER"), ("9", "$ACADVER"), ("1", "AC1027"),
             ("9", "$DWGCODEPAGE"), ("3", "ANSI_1252"), ("9", "$TDCREATE"), ("40", "2460437.29733796"),
             ("9", "$TDUCREATE"), ("40", "2460437.21400463"), ("9", "$TDUPDATE"), ("40", "2460438.0"),
             ("9", "$TDUUPDATE"), ("40", "2460437.91666667"), ("9", "$TDINDWG"), ("40", "0.0625"),
             ("9", "$LASTSAVEDBY"), ("1", "RMCANARY_USER"), ("9", "$FINGERPRINTGUID"),
             ("2", "{11111111-2222-3333-4444-555555555555}"), ("9", "$INSUNITS"), ("70", "4"), ("0", "ENDSEC"),
             ("0", "SECTION"), ("2", "TABLES"), ("0", "TABLE"), ("2", "LAYER"), ("0", "LAYER"), ("2", "RMCANARY_Ebene"),
             ("0", "ENDTAB"), ("0", "ENDSEC"), ("0", "SECTION"), ("2", "ENTITIES"), ("0", "LINE"), ("8", "0"),
             ("0", "LINE"), ("8", "0"), ("0", "CIRCLE"), ("8", "0"), ("0", "ENDSEC"), ("0", "SECTION"),
             ("2", "OBJECTS"), ("0", "IMAGEDEF"), ("1", f"{USERPATH}\\plan.png"), ("0", "ENDSEC"), ("0", "EOF")]
    return "".join(f"{c:>3}\n{v}\n" for c, v in pairs)


def ply() -> bytes:
    return (b"ply\nformat ascii 1.0\ncomment Created by Polycam\ncomment TextureFile scan_RMCANARY.jpg\n"
            b"element vertex 3\nproperty float x\nproperty float y\nproperty float z\nproperty uchar red\n"
            b"property uchar green\nproperty uchar blue\nelement face 1\nproperty list uchar int vertex_indices\n"
            b"end_header\n0 0 0 255 0 0\n1 0 0 0 255 0\n0 1 0 0 0 255\n3 0 1 2\n")


def step() -> str:
    return ("ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('RMCANARY Halterung'),'2;1');\n"
            "FILE_NAME('C:\\\\Users\\\\RMCANARY_USER\\\\halter.step','2024-05-06T07:08:09',('RMCANARY_AUTHOR'),"
            "('Canary Werkstatt'),'SwSTEP 2.0','SolidWorks 2023','');\n"
            "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));\nENDSEC;\nDATA;\n"
            "#1=PRODUCT('Halter','Halter RMCANARY','',(#2));\n#3=PERSON('u1','Vogel','RMCANARY_VORNAME',$,$,$);\n"
            "#4=ORGANIZATION('o1','Canary Werkstatt','');\nENDSEC;\nEND-ISO-10303-21;\n")


def threemf() -> bytes:
    model = ('<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" xml:lang="de-DE" '
             'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
             'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021">'
             '<metadata name="Application">BambuStudio-01.09.00.70</metadata>'
             '<metadata name="Designer">RMCANARY_DESIGNER</metadata>'
             '<metadata name="DesignerUserId">1234567890</metadata>'
             '<metadata name="CreationDate">2024-05-06</metadata>'
             '<metadata name="Title">RMCANARY Vase</metadata>'
             '<resources><object id="1" type="model"><mesh><vertices/><triangles/></mesh></object></resources>'
             '<build><item objectid="1"/></build></model>')
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types/>')
        z.writestr("3D/3dmodel.model", model)
        z.writestr("Metadata/Slic3r_PE.config", "; generated by PrusaSlicer 2.7.1+win64 on 2024-05-06 at 07:08:09 UTC\n"
                                                "; printer_settings_id = Original Prusa MK4 RMCANARY\n")
        z.writestr("Metadata/thumbnail.png", png_bytes())
    return out.getvalue()


def dae() -> str:
    return ('<?xml version="1.0" encoding="utf-8"?>\n<COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema" '
            'version="1.4.1"><asset><contributor><author>RMCANARY_AUTHOR</author>'
            '<author_email>rmcanary@example.org</author_email><authoring_tool>OpenCOLLADA for 3ds Max</authoring_tool>'
            '<source_data>file:///C:/Users/RMCANARY_USER/szene.max</source_data></contributor>'
            '<created>2024-05-06T07:08:09Z</created><unit name="meter" meter="1"/><up_axis>Z_UP</up_axis></asset>'
            '<library_images><image id="i1"><init_from>file:///C:/Users/RMCANARY_USER/stoff.jpg</init_from></image>'
            '</library_images><library_visual_scenes><visual_scene id="s"><node name="RMCANARY_Sofa"/></visual_scene>'
            '</library_visual_scenes></COLLADA>')
