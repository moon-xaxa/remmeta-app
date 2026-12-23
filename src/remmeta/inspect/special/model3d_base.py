"""3D und CAD: Gruppen, Grenzen und gemeinsame Hilfen (Teil von ``model3d.py``)."""

from __future__ import annotations

import math
import re

from .. import fmt
from ..model import RISK_INFO, AnalyzerResult
from ..sensitive import CAT_SOFTWARE, CAT_TEXT
from .docutil import add_path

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
