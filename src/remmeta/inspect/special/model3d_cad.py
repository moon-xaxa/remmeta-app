"""CAD: DXF/DWG und STEP (Teil von ``model3d.py``)."""

from __future__ import annotations

import datetime as dt
import re
import struct

from .. import fmt
from ..base import FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from ..sensitive import CAT_LINK_ID, CAT_PERSON, CAT_PLACE, CAT_SOFTWARE, CAT_TEXT, CAT_TIME
from .docutil import add_path
from .model3d_base import _PATHLIKE, G, G_MORE, MAX_PARSE, _names, _ref, _software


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
