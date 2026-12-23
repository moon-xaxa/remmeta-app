"""TA5b: Randfälle 3D/CAD. Selbst gebaute Dateien mit ausgedachten Werten (RMCANARY); die Gegenproben mit Blender 5.3
(bpy) und ezdxf stehen in PLAN-ANZEIGE.md Abschnitt 31."""

from __future__ import annotations

import io
import json
import struct
import zipfile

import fixtures_v6i as F
from test_v6i import _vals

from remmeta.inspect import inspect_path
from remmeta.inspect.base import Options
from remmeta.inspect.model import RISK_WARN
from remmeta.inspect.special import model3d_base, model3d_cad, model3d_mesh, model3d_scene

G3, GP, GN, GM = model3d_base.G, model3d_base.G_PATHS, model3d_base.G_NAMES, model3d_base.G_MORE
O = Options(engines=False)


def _run(tmp_path, name: str, data: bytes | str):
    p = tmp_path / name
    p.write_bytes(data.encode() if isinstance(data, str) else data)
    return inspect_path(p, O)


# --- STL, MTL, glTF, Blender ------------------------------------------------------------------------------------

def test_stl_mtl_gltf_blend(tmp_path):
    # Text-STL in Großbuchstaben; binäre STL mit „solid …“ im Kopf (SolidWorks) und Anhang
    r = _run(tmp_path, "gross.stl", "SOLID RMCANARY\r\n FACET NORMAL 0 0 1\r\n OUTER LOOP\r\n VERTEX 0 0 0\r\n"
             " VERTEX 2 0 0\r\n VERTEX 0 3 0\r\n ENDLOOP\r\n ENDFACET\r\nENDSOLID\r\n")
    assert r.kind == "stl" and _vals(r, G3, "Dreiecke") == ["1"]
    assert _vals(r, G3, "Abmessungen") == ["2 × 3 × 0 (Einheit nicht gespeichert)"]
    r = _run(tmp_path, "sw.stl", F.stl_binary(b"solid RMCANARY_Teil".ljust(80, b" ")) + b"\x00" * 7)
    assert r.kind == "stl" and _vals(r, G3, "Format") == ["STL (binär)"]
    assert _vals(r, G3, "Daten nach dem Ende") == ["7 B"]
    assert _vals(r, G3, "Abmessungen") == ["10 × 20 × 5 (Einheit nicht gespeichert)"]
    assert _vals(r, G3, "Farben je Dreieck")
    # MTL: Optionen mit Wörtern vor dem Pfad, Leerzeichen im Pfad
    assert model3d_mesh._mtl_path("-clamp on -blendu off -o 0 0 C:\\Meine Texturen\\holz alt.jpg") == \
        "C:\\Meine Texturen\\holz alt.jpg"
    assert model3d_mesh._mtl_path("-type sphere  -bm 0.3 env.hdr") == "env.hdr"
    # glTF 1.0 (Objekte statt Listen) und eigene Eigenschaften an Knoten (Blender „Custom Properties“)
    r = _run(tmp_path, "alt.gltf", json.dumps({"asset": {"version": "1.0"}, "images": {
        "i": {"uri": "file:///C:/Users/RMCANARY_USER/Mein%20Bild.png"}}}))
    assert _vals(r, GP, "Bilddatei") == ["file:///C:/Users/RMCANARY_USER/Mein Bild.png"]
    doc = F.gltf_doc([])
    doc["nodes"][0]["extras"] = {"kunde": "RMCANARY Kunde", "author": "RMCANARY_AUTOR"}
    r = _run(tmp_path, "extras.gltf", json.dumps(doc))
    assert _vals(r, GM, "Zusatzangabe an Knoten „RMCANARY_Wohnung“: kunde") == ["RMCANARY Kunde"]
    assert any(f.risk == RISK_WARN for f in r.groups[GM] if f.name.endswith(": author"))
    # Blender: Inhalt eines Textblocks (Zeilen in DATA-Blöcken nach dem TX-Block)
    tx = b"\x00" * 32 + b"TXRMCANARY_Notizen\x00" + b"\x00" * 20
    line_struct = b"\x00" * 16 + b"\x08\x00\x00\x00" + b"\x00" * 12
    blend = F.blend().replace(F._bblock(b"ENDB", b""), b"") + F._bblock(b"TX", tx) + \
        F._bblock(b"DATA", line_struct) + F._bblock(b"DATA", b"Kunde: RMCANARY Firma\x00") + \
        F._bblock(b"DATA", b"Tel. 0123\x00") + F._bblock(b"ENDB", b"")
    r = _run(tmp_path, "notiz.blend", blend)
    assert _vals(r, GN, "Inhalt von Text „RMCANARY_Notizen“") == ["Kunde: RMCANARY Firma\nTel. 0123"]
    assert _vals(r, G3, "Gespeichert unter") == [F.USERPATH + "\\RMCANARY_szene.blend"]  # Pfade weiter da


# --- FBX --------------------------------------------------------------------------------------------------------

def test_fbx_61_and_node_limit(tmp_path):
    n = F._n
    p60 = [n("Property", ["DocumentUrl", "KString", "", F.USERPATH + "\\RMCANARY_61.fbx"]),
           n("Property", ["Original|ApplicationName", "KString", "", "Maya"])]
    objs = n("Objects", [], [
        n("Model", ["Model::RMCANARY_Altmodell", "Mesh"]), n("Material", ["Material::Lack", ""]),
        n("SceneInfo", ["SceneInfo::GlobalInfo", "UserData"], [
            n("MetaData", [], [n("Author", ["RMCANARY_AUTOR61"])]), n("Properties60", [], p60)])])
    data = b"Kaydara FBX Binary  \x00\x1a\x00" + struct.pack("<I", 6100)
    for node in (n("FBXHeaderExtension", [], [n("Creator", ["FBX SDK/FBX Plugins version 2009.3"])]), objs,
                 n("CreationTime", ["2009-05-06 07:08:09:000"])):
        data += node(len(data))
    data += b"\x00" * 13 + b"\x00" * 160
    r = _run(tmp_path, "alt.fbx", data)
    assert _vals(r, G3, "Format") == ["FBX 6.1 (binär)"]
    assert _vals(r, G3, "Metadaten: Author") == ["RMCANARY_AUTOR61"]
    assert _vals(r, GP, "Gespeichert unter") == [F.USERPATH + "\\RMCANARY_61.fbx"]
    assert _vals(r, G3, "Ursprung: Programm") == ["Maya"]
    assert _vals(r, G3, "Erstellt am") == ["06.05.2009 07:08:09"]
    assert _vals(r, GN, "Objekte (1)") == ["RMCANARY_Altmodell"]
    # sehr viele Knoten: abbrechen, das Gelesene behalten
    nodes, full = model3d_scene._fbx_parse(F.fbx_binary(), 7400, limit_nodes=5)
    assert not full and nodes and nodes[0].name == "FBXHeaderExtension"
    # Text-FBX 6.1: „Property:“ mit vier Werten
    r = _run(tmp_path, "alt_text.fbx", '; FBX 6.1.0 project file\nObjects:  {\n\tModel: "Model::RMCANARY", "Mesh" {\n'
             '\t}\n\tSceneInfo: "SceneInfo::GlobalInfo", "UserData" {\n\t\tProperties60:  {\n'
             f'\t\t\tProperty: "DocumentUrl", "KString", "", "{F.USERPATH}\\\\x.fbx"\n\t\t}}\n\t}}\n}}\n'
             'CreationTime: "2010-05-06 07:08:09:000"\n')
    assert _vals(r, GP, "Gespeichert unter") == [F.USERPATH + "\\\\x.fbx"]
    assert _vals(r, G3, "Erstellt am") == ["06.05.2010 07:08:09"]


# --- DXF --------------------------------------------------------------------------------------------------------

def _dxf_binary(pairs: list[tuple[int, object]]) -> bytes:
    out = b"AutoCAD Binary DXF\r\n\x1a\x00"
    for code, val in pairs:
        out += struct.pack("<h", code)
        t = model3d_cad._dxf_type(code)
        out += (str(val).encode("cp1252") + b"\x00") if t == "s" else struct.pack("<" + t, val)
    return out


def test_dxf_header_codepage_binary(tmp_path):
    # Wert mit Gruppencode 2 im Kopf ($DIMSTYLE) darf den Abschnitt nicht beenden; AutoCAD-Julianisch ab Mitternacht
    pairs = [("0", "SECTION"), ("2", "HEADER"), ("9", "$ACADVER"), ("1", "AC1015"), ("9", "$DWGCODEPAGE"),
             ("3", "ANSI_1252"), ("9", "$DIMSTYLE"), ("2", "Standard"), ("9", "$TDCREATE"), ("40", "2451545.25"),
             ("9", "$TDUCREATE"), ("40", "2451545.2083333333"), ("9", "$LASTSAVEDBY"), ("1", "RMCANARY_Jürgen"),
             ("0", "ENDSEC"), ("0", "SECTION"), ("2", "TABLES"), ("0", "TABLE"), ("2", "LAYER"), ("0", "LAYER"),
             ("2", "Grundstück"), ("0", "ENDTAB"), ("0", "ENDSEC"), ("0", "EOF")]
    text = "".join(f"{c:>3}\r\n{v}\r\n" for c, v in pairs).encode("cp1252")
    r = _run(tmp_path, "r2000.dxf", text)
    assert _vals(r, G3, "Erstellt") == ["01.01.2000 06:00:00 (Ortszeit)"]
    assert _vals(r, G3, "Zeitzone") == ["UTC+01:00"]
    assert _vals(r, G3, "Zuletzt gespeichert von") == ["RMCANARY_Jürgen"]
    assert _vals(r, GN, "Ebenen (Layer) (1)") == ["Grundstück"]
    # binäres DXF (R13+: Gruppencodes mit 2 Byte)
    binp = [(0, "SECTION"), (2, "HEADER"), (9, "$ACADVER"), (1, "AC1032"), (9, "$LASTSAVEDBY"), (1, "RMCANARY_BIN"),
            (9, "$TDCREATE"), (40, 2451545.5), (9, "$INSUNITS"), (70, 4), (0, "ENDSEC"), (0, "SECTION"),
            (2, "ENTITIES"), (0, "LINE"), (8, "0"), (10, 1.0), (0, "ENDSEC"), (0, "EOF")]
    r = _run(tmp_path, "bin.dxf", _dxf_binary(binp))
    assert _vals(r, G3, "Format") == ["DXF (binär), AutoCAD 2018 (AC1032)"]
    assert _vals(r, G3, "Zuletzt gespeichert von") == ["RMCANARY_BIN"]
    assert _vals(r, G3, "Erstellt") == ["01.01.2000 12:00:00 (Ortszeit)"]
    assert _vals(r, GM, "Einheit") == ["Millimeter"]
    assert _vals(r, G3, "Inhalt") == ["1 Elemente (1 LINE)"]
    r = _run(tmp_path, "kaputt.dxf", _dxf_binary(binp)[:90])
    assert any("nur teilweise" in str(v) for v in _vals(r, G3, "Hinweis"))


# --- STEP, IFC --------------------------------------------------------------------------------------------------

def test_step_placeholders_and_ifc(tmp_path):
    step = ("ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION((''),'2;1');\nFILE_NAME('Open CASCADE Shape Model',"
            "'2024-05-06T07:08:09',('Author'),(\n 'Open CASCADE'),'Open CASCADE STEP processor 7.7','FreeCAD',"
            "'Unknown');\nFILE_SCHEMA(('AUTOMOTIVE_DESIGN'));\nENDSEC;\nDATA;\n"
            "#1=ORGANIZATION('o','Fa. M\\X2\\00FC\\X0\\ller \\X4\\0001F600\\X0\\','');\nENDSEC;\nEND-ISO-10303-21;\n")
    r = _run(tmp_path, "teil.step", step)
    assert not _vals(r, G3, "Autor") and not _vals(r, G3, "Organisation") and not _vals(r, G3, "Freigabe")
    assert _vals(r, G3, "Organisation im Modell") == ["Fa. Müller \U0001F600"]
    ifc = ("ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION((''),'2;1');\nFILE_NAME('Haus.ifc','2024-05-06T07:08:09',"
           "('RMCANARY_ARCH'),(''),'IFC Exporter','Autodesk Revit 2024','');\nFILE_SCHEMA(('IFC4'));\nENDSEC;\n"
           "DATA;\n#1=IFCPERSON($,'RMCANARY_Nachname','RMCANARY_Vorname',$,$,$,$,$);\n"
           "#2=IFCORGANIZATION($,'RMCANARY Architekten',$,$,$);\n"
           "#5=IFCOWNERHISTORY(#3,#4,$,.NOCHANGE.,$,$,$,1714979289);\n"
           "#6=IFCPOSTALADDRESS($,$,$,$,('RMCANARY-Weg 1'),$,'Musterstadt',$,'12345','Deutschland');\n"
           "#7=IFCSITE('0a',#5,'Grundstück',$,$,$,$,$,.ELEMENT.,(47,8,30,0),(-19,-34,-45,0),520.,$,#6);\n"
           "#8=IFCBUILDING('0b',#5,'Haus RMCANARY',$,$,$,$,$,.ELEMENT.,$,$,#6);\nENDSEC;\nEND-ISO-10303-21;\n")
    r = _run(tmp_path, "haus.ifc", ifc)
    assert r.kind == "step" and not r.warnings[:0]
    assert not any("passt nicht" in w for w in r.warnings)
    assert _vals(r, G3, "Format") == ["IFC (Gebäudemodell, IFC4)"]
    assert _vals(r, G3, "Person im Modell") == ["RMCANARY_Vorname RMCANARY_Nachname"]
    assert _vals(r, G3, "Adresse") == ["RMCANARY-Weg 1, 12345, Musterstadt, Deutschland"]
    assert _vals(r, G3, "Lage des Grundstücks") == ["47.141667, -19.579167"]
    assert _vals(r, G3, "Erstellt (Eigentümerverlauf)") == ["06.05.2024 07:08 UTC"]
    assert _vals(r, GN, "Gebäude (1)") == ["Haus RMCANARY"]
    # verdoppelte Backslashes (STEP, JSON) sind kein Netzwerkpfad
    r = _run(tmp_path, "pfad.step", step.replace("'Open CASCADE Shape Model'",
                                                 "'C:\\\\Users\\\\RMCANARY_USER\\\\teil.step'"))
    assert not any("Netzwerkpfad" in w for w in r.warnings)
    assert _vals(r, G3, "Benutzername aus Pfad") == ["RMCANARY_USER"]


# --- 3MF --------------------------------------------------------------------------------------------------------

def test_3mf_slicers(tmp_path):
    def mk(files: dict[str, str]) -> bytes:
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            for k, v in files.items():
                z.writestr(k, v)
        return out.getvalue()

    model = ('<?xml version="1.0"?><model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/'
             'core/2015/02"><metadata name="ProfileCover">Metadata/plate_1.png</metadata>'
             '<metadata name="ProfileUserName">RMCANARY_KONTO</metadata>'
             '<resources><object id="1" name="RMCANARY_Teil.stl" type="model"/></resources></model>')
    files = {"3D/3dmodel.model": model,
             "Metadata/Slic3r_PE_model.config": '<config><object id="1"><volume><metadata type="volume" '
             f'key="source_file" value="{F.USERPATH}\\halter.stl"/></volume></object></config>',
             "Metadata/slice_info.config": '<config><header><header_item key="X-BBL-Client-Version" '
             'value="01.09.00.70"/></header><plate><metadata key="prediction" value="5025"/>'
             '<metadata key="weight" value="12.34"/></plate></config>',
             "Metadata/project_settings.config": json.dumps({"filament_settings_id": ["Bambu PLA Basic", ""]}),
             "Cura/drucker.global.cfg": "[general]\nversion = 4\nname = RMCANARY Drucker\n\n[metadata]\ntype = x\n"}
    r = _run(tmp_path, "druck.3mf", mk(files))
    assert _vals(r, GP, "Quelldatei (Slicer)") == [F.USERPATH + "\\halter.stl"]
    assert _vals(r, GP, "ProfileCover") == ["Metadata/plate_1.png"]
    assert [f.risk for f in r.groups[G3] if f.name == "ProfileUserName"] == [RISK_WARN]
    assert _vals(r, GN, "Objekte (Namen) (1)") == ["RMCANARY_Teil.stl"]
    assert _vals(r, GM, "Druckzeit (geschätzt)") == ["1:23:45 h"]
    assert _vals(r, GM, "Filament") == ["12.34 g"]
    assert _vals(r, GM, "Einstellung filament_settings_id") == ["Bambu PLA Basic"]
    assert _vals(r, GM, "Profil (Cura)") == ["RMCANARY Drucker"]
