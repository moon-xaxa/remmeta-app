"""3D-Modelle und CAD: STL, OBJ/MTL, glTF/GLB, FBX, Blender, DXF/DWG, PLY, STEP, 3MF, COLLADA.

Was 3D- und CAD-Dateien verraten: das **Programm** (oft mit Version), **Pfade zu Texturen und Quelldateien**
(mit Benutzername), bei FBX den Speicherort der Originaldatei und Zeitstempel, bei Blender den **Pfad, unter dem
die Datei gespeichert wurde**, und ein Vorschaubild der Szene, bei DXF/DWG den **Benutzernamen des letzten
Speicherns** und die Bearbeitungszeit, bei STEP **Autor und Firma**, bei 3MF (3D-Druck) Designer- und Konto-Kennungen
des Slicers. Eigene kleine Leser: die verbreiteten Bibliotheken (trimesh, ezdxf, pygltflib) bringen große
Abhängigkeiten mit (numpy) und lesen gerade die Kopf- und Metadaten nicht vollständig.
"""

from __future__ import annotations

import struct

from ..base import Context, FileInput
from ..model import AnalyzerResult
from .model3d_base import G, G_PATHS, KINDS, MAX_FILE
from .model3d_cad import _dwg, _dxf, _step
from .model3d_mesh import _mtl, _obj, _ply, _stl
from .model3d_scene import _blend, _fbx_ascii, _fbx_binary, _gltf
from .model3d_xml import _3mf, _dae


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
