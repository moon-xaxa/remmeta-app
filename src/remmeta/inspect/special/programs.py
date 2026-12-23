"""Programme und kompilierte Dateien: was beim Bauen hängen bleibt (Pfade mit Benutzernamen, Werkzeuge,
Zeitpunkte, Signaturen).

- Windows-PE (exe/dll): Rich-Header (Compiler, Bau-Kennung), Authenticode-Signatur, Sprache der Ressourcen, Manifest,
  .NET, Reproduzierbarkeit (Versionsinfo, PDB-Pfad und Zeitstempel zeigt ExifTool)
- ELF (Linux): Build-ID, Compiler (.comment), Quell- und Bauordner aus den Debug-Infos, RPATH, Bibliotheken
- Mach-O (macOS): UUID, Mindest-/SDK-Version, Signatur mit Team-ID und Entwicklername, Bauordner aus der Symboltabelle
- Go-Programme (alle drei Formate): Modulpfad, Abhängigkeiten, Bau-Einstellungen, Git-Stand
- .pyc: Python-Version, Zeitstempel und Pfad der Quelldatei; .class/.jar: Java-Version, Quelldatei, MANIFEST.MF
  (Built-By = Benutzername), Maven-Daten, Signatur; .apk: Signatur; WebAssembly: Werkzeuge (producers), Debug-Infos
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import struct
import zipfile
from collections import Counter

from .. import fmt
from ..base import Context, FileInput, ZIP_ERRORS
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from ..sensitive import CAT_LINK_ID, CAT_PERSON, CAT_SOFTWARE, CAT_TEXT, CAT_TIME
from .applefiles import codesign_fields, parse_codesign
from .docutil import add_path, cert_names, find_paths, user_of_path

G_PE = "Windows-Programm"
G_ELF = "Linux-Programm (ELF)"
G_MACHO = "macOS-Programm (Mach-O)"
G_GO = "Go-Bauinfos"
G_PY = "Python-Bytecode"
G_JAVA = "Java"
G_WASM = "WebAssembly"
MAX_PROGRAM = 512 * 1024 * 1024
LCID = {0x0407: "Deutsch (Deutschland)", 0x0807: "Deutsch (Schweiz)", 0x0C07: "Deutsch (Österreich)",
        0x0409: "Englisch (USA)", 0x0809: "Englisch (Großbritannien)", 0x040C: "Französisch", 0x0410: "Italienisch",
        0x0C0A: "Spanisch", 0x0413: "Niederländisch", 0x0415: "Polnisch", 0x0419: "Russisch", 0x041F: "Türkisch",
        0x0804: "Chinesisch (vereinfacht)", 0x0404: "Chinesisch (traditionell)", 0x0411: "Japanisch",
        0x0412: "Koreanisch", 0x0401: "Arabisch", 0x0416: "Portugiesisch (Brasilien)", 0x0816: "Portugiesisch",
        0x0405: "Tschechisch", 0x040E: "Ungarisch", 0x041D: "Schwedisch", 0x0406: "Dänisch", 0x0414: "Norwegisch",
        0x040B: "Finnisch", 0x0408: "Griechisch", 0x040D: "Hebräisch", 0x0422: "Ukrainisch"}


def _path_or_text(r: AnalyzerResult, group: str, label: str, value: str, note: str = "") -> None:
    """Pfade mit Benutzername gelb (Pfad), andere Bau-Pfade nur als Hinweis."""
    if user_of_path(value) or value.startswith("\\\\"):
        add_path(r, group, label, value, note)
    else:
        r.add(group, label, value, risk=RISK_INFO, note=note)


# --- Go -----------------------------------------------------------------------------------------------------------

def _uvarint(b: bytes, pos: int) -> tuple[int, int]:
    n = shift = 0
    while pos < len(b):
        c = b[pos]
        pos += 1
        n |= (c & 0x7F) << shift
        if not c & 0x80:
            return n, pos
        shift += 7
    raise ValueError("Ende")


def go_buildinfo(data) -> dict | None:
    """Bauinfos eines Go-Programms (ab Go 1.18): Version und Modul-Text („path …\\nmod …\\ndep …\\nbuild …“)."""
    i = data.find(b"\xff Go buildinf:", 0, min(len(data), MAX_PROGRAM))
    if i < 0:
        return None
    head = bytes(data[i:i + 32])
    if len(head) < 32 or not head[15] & 2:
        return {"version": "", "mod": ""}  # älteres Format mit Zeigern: nur „Go-Programm“
    try:
        blob = bytes(data[i + 32:i + 32 + (1 << 20)])
        n, pos = _uvarint(blob, 0)
        version = blob[pos:pos + n].decode("utf-8", "replace")
        pos += n
        n, pos = _uvarint(blob, pos)
        mod = blob[pos:pos + n]
        if len(mod) >= 33 and mod[-17] == 0x0A:
            mod = mod[16:-16]
        return {"version": version, "mod": mod.decode("utf-8", "replace")}
    except ValueError:
        return None


def go_fields(r: AnalyzerResult, info: dict | None) -> None:
    if info is None:
        return
    r.add(G_GO, "Go-Version", info["version"] or "Go-Programm (älteres Format)", risk=RISK_INFO, cat=CAT_SOFTWARE)
    deps = 0
    trimpath = False
    for line in info["mod"].splitlines():
        kind, _, rest = line.partition("\t")
        if kind == "path":
            r.add(G_GO, "Hauptpaket", rest, risk=RISK_INFO)
        elif kind == "mod":
            r.add(G_GO, "Modul", rest.replace("\t", " "), risk=RISK_INFO,
                  note="Modulpfad, oft mit Name des Entwicklers oder der Firma (z. B. github.com/name/…)")
        elif kind == "dep":
            deps += 1
        elif kind == "build":
            key, _, val = rest.partition("=")
            if key == "-trimpath" and val == "true":
                trimpath = True
            if key in ("vcs.revision", "vcs.time", "vcs.modified", "vcs", "-ldflags", "-tags", "GOOS", "GOARCH",
                       "CGO_ENABLED", "-compiler", "-buildmode"):
                label = {"vcs.revision": "Git-Stand", "vcs.time": "Zeit des Git-Stands",
                         "vcs.modified": "Ungespeicherte Änderungen beim Bauen"}.get(key, key)
                r.add(G_GO, label, val, risk=RISK_INFO if key.startswith("vcs") else "",
                      cat=CAT_TIME if key == "vcs.time" else (CAT_LINK_ID if key == "vcs.revision" else ""))
    if deps:
        r.add(G_GO, "Abhängigkeiten", fmt.num(deps))
    if info["mod"] and not trimpath:
        r.add(G_GO, "Ohne -trimpath gebaut", "Pfade vom Bau-Rechner stehen im Programm (siehe „Lesbare Texte“)",
              risk=RISK_INFO)


# --- Windows-PE ---------------------------------------------------------------------------------------------------

_RICH_TOOLS = {0x0001: "Import (alt)", 0x0102: "Linker", 0x0104: "C-Compiler", 0x0105: "C++-Compiler",
               0x0103: "Assembler", 0x00FF: "Ressourcen-Compiler", 0x0101: "Export", 0x0100: "Import"}


class PeDetails:
    name = "Windows-Programm"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "pe" and 64 < f.size <= MAX_PROGRAM

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        import pefile

        r = AnalyzerResult()
        try:
            pe = pefile.PE(str(f.path), fast_load=True)
            pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY[k] for k in (
                "IMAGE_DIRECTORY_ENTRY_RESOURCE", "IMAGE_DIRECTORY_ENTRY_DEBUG", "IMAGE_DIRECTORY_ENTRY_COM_DESCRIPTOR")])
        except (pefile.PEFormatError, OSError, ValueError, struct.error) as e:
            r.add(G_PE, "Hinweis", f"nicht lesbar: {e}")
            return r
        try:
            self._rich(pe, r)
            self._debug(pe, r)
            self._signature(pe, f, r)
            self._resources(pe, r)
            self._dotnet(pe, r)
            names = [s.Name.rstrip(b"\x00").decode("latin-1", "replace") for s in pe.sections]
            r.add(G_PE, "Abschnitte", ", ".join(names[:30]))
            if any(n.upper().startswith("UPX") for n in names):
                r.add(G_PE, "Gepackt", "UPX", note="Inhalt komprimiert; Analyse nur eingeschränkt möglich")
        finally:
            pe.close()
        go_fields(r, go_buildinfo(f.data))
        return r

    @staticmethod
    def _rich(pe, r: AnalyzerResult) -> None:
        rich = pe.parse_rich_header()
        if not rich:
            r.add(G_PE, "Rich-Header", "keiner (nicht mit Microsoft-Werkzeugen gebaut, z. B. Go, Rust/GNU, MinGW)")
            return
        vals = rich.get("values") or []
        tools: Counter = Counter()
        builds: set[int] = set()
        for i in range(0, len(vals) - 1, 2):
            comp = vals[i]
            prod, build = comp >> 16, comp & 0xFFFF
            if build:
                builds.add(build)
            tools[prod] += 1
        clear = rich.get("clear_data") or b""
        if clear:
            r.add(G_PE, "Rich-Header-Kennung", hashlib.md5(clear).hexdigest(), risk=RISK_INFO, cat=CAT_LINK_ID,
                  note="Fingerabdruck der Werkzeug-Ausstattung: gleich bei Programmen vom selben Bau-Rechner/Projekt")
        if builds:
            r.add(G_PE, "Compiler-Builds (Visual Studio)", ", ".join(str(b) for b in sorted(builds)[-12:]),
                  risk=RISK_INFO, cat=CAT_SOFTWARE, note="interne Build-Nummern von MSVC: verraten die Visual-Studio-Version")
        r.add(G_PE, "Rich-Header-Einträge", fmt.num(len(vals) // 2))

    @staticmethod
    def _debug(pe, r: AnalyzerResult) -> None:
        repro = False
        for entry in getattr(pe, "DIRECTORY_ENTRY_DEBUG", []) or []:
            typ = entry.struct.Type
            if typ == 16:
                repro = True
            info = getattr(entry, "entry", None)
            if typ == 2 and info is not None and hasattr(info, "PdbFileName"):
                pdb = info.PdbFileName.rstrip(b"\x00").decode("utf-8", "replace")
                if user_of_path(pdb) or pdb.startswith("\\\\"):
                    add_path(r, G_PE, "PDB-Pfad (Bau-Rechner)", pdb, "Ordner, in dem das Programm gebaut wurde")
                sig = getattr(info, "Signature_String", None) or ""
                if sig:
                    r.add(G_PE, "PDB-Kennung", f"{sig} (Alter {getattr(info, 'Age', '?')})", risk=RISK_INFO,
                          cat=CAT_LINK_ID, note="verbindet das Programm mit seiner Debug-Datei (.pdb)")
        if repro:
            r.add(G_PE, "Reproduzierbarer Build", "ja", note="der Zeitstempel ist dann eine Prüfsumme, keine echte Uhrzeit")

    @staticmethod
    def _signature(pe, f: FileInput, r: AnalyzerResult) -> None:
        import pefile

        d = pe.OPTIONAL_HEADER.DATA_DIRECTORY[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_SECURITY"]]
        if not d.VirtualAddress or not d.Size or d.VirtualAddress + d.Size > f.size:
            r.add(G_PE, "Digitale Signatur", "keine")
            return
        blob = bytes(f.data[d.VirtualAddress + 8:d.VirtualAddress + d.Size])
        names = cert_names(blob, 24)
        r.add(G_PE, "Digitale Signatur", "; ".join(names) if names else "vorhanden", risk=RISK_INFO,
              cat=CAT_PERSON if names else "", note="Namen aus den Zertifikaten (Aussteller und Herausgeber)")

    @staticmethod
    def _resources(pe, r: AnalyzerResult) -> None:
        import pefile

        langs: Counter = Counter()
        manifest = b""
        for typ in getattr(getattr(pe, "DIRECTORY_ENTRY_RESOURCE", None), "entries", []) or []:
            for ident in getattr(getattr(typ, "directory", None), "entries", []) or []:
                for lang in getattr(getattr(ident, "directory", None), "entries", []) or []:
                    lcid = (lang.data.sublang << 10) | lang.data.lang if hasattr(lang, "data") else 0
                    if lcid:
                        langs[lcid] += 1
                    if typ.id == 24 and not manifest and hasattr(lang, "data"):
                        st = lang.data.struct
                        try:
                            manifest = pe.get_data(st.OffsetToData, min(st.Size, 1 << 20))
                        except (pefile.PEFormatError, ValueError, TypeError, AttributeError):
                            r.unread(G_PE, ["Manifest"])
        if langs:
            r.add(G_PE, "Sprache der Ressourcen", ", ".join(LCID.get(k, f"0x{k:04X}") for k, _ in langs.most_common(5)),
                  risk=RISK_INFO, note="Spracheinstellung beim Bauen; kann auf das Herkunftsland hinweisen")
        if manifest:
            text = manifest.decode("utf-8", "replace")
            m = re.search(r'requestedExecutionLevel[^>]*level="([^"]+)"', text)
            if m:
                r.add(G_PE, "Benötigt Rechte", {"requireAdministrator": "Administrator", "asInvoker": "normale",
                                                "highestAvailable": "höchste verfügbare"}.get(m.group(1), m.group(1)))
            m = re.search(r'<assemblyIdentity[^>]*name="([^"]+)"', text)
            if m:
                r.add(G_PE, "Manifest-Name", m.group(1), risk=RISK_INFO)

    @staticmethod
    def _dotnet(pe, r: AnalyzerResult) -> None:
        import pefile

        d = pe.OPTIONAL_HEADER.DATA_DIRECTORY[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_COM_DESCRIPTOR"]]
        if not d.VirtualAddress:
            return
        try:
            clr = pe.get_data(d.VirtualAddress, 72)
            md_rva = struct.unpack_from("<I", clr, 8)[0]
            md = pe.get_data(md_rva, 256)
            if md[:4] == b"BSJB":
                n = struct.unpack_from("<I", md, 12)[0]
                r.add(G_PE, ".NET-Programm", "Laufzeit " + md[16:16 + n].rstrip(b"\x00").decode("ascii", "replace"),
                      risk=RISK_INFO, cat=CAT_SOFTWARE)
        except Exception:  # noqa: BLE001 - beschädigte CLR-Daten
            r.add(G_PE, ".NET-Programm", "ja")


# --- ELF --------------------------------------------------------------------------------------------------------

class ElfDetails:
    name = "ELF-Programm"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "elf" and 64 < f.size <= MAX_PROGRAM

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        from elftools.common.exceptions import ELFError
        from elftools.elf.dynamic import DynamicSection
        from elftools.elf.elffile import ELFFile
        from elftools.elf.sections import NoteSection

        r = AnalyzerResult()
        try:
            fh = open(f.path, "rb")
        except OSError as e:
            r.add(G_ELF, "Hinweis", str(e))
            return r
        with fh:
            try:
                elf = ELFFile(fh)
                r.add(G_ELF, "Art", f"{elf.header.e_type}, {elf.get_machine_arch()}, {elf.elfclass} Bit")
                comment = elf.get_section_by_name(".comment")
                if comment is not None:
                    parts = [x.decode("utf-8", "replace") for x in comment.data()[:4096].split(b"\x00") if x.strip()]
                    for p in dict.fromkeys(parts):
                        r.add(G_ELF, "Compiler", p, risk=RISK_INFO, cat=CAT_SOFTWARE)
                for sec in elf.iter_sections():
                    if isinstance(sec, NoteSection):
                        for note in sec.iter_notes():
                            if note["n_type"] == "NT_GNU_BUILD_ID":
                                r.add(G_ELF, "Build-ID", note["n_desc"], risk=RISK_INFO, cat=CAT_LINK_ID,
                                      note="eindeutig pro Bau: verbindet Programm und Debug-Dateien")
                    elif isinstance(sec, DynamicSection):
                        needed = []
                        for tag in sec.iter_tags():
                            if tag.entry.d_tag == "DT_NEEDED":
                                needed.append(tag.needed)
                            elif tag.entry.d_tag in ("DT_RPATH", "DT_RUNPATH"):
                                val = tag.rpath if tag.entry.d_tag == "DT_RPATH" else tag.runpath
                                for p in val.split(":"):
                                    _path_or_text(r, G_ELF, "Suchpfad für Bibliotheken (RPATH)", p)
                            elif tag.entry.d_tag == "DT_SONAME":
                                r.add(G_ELF, "Bibliotheksname", tag.soname)
                        if needed:
                            r.add(G_ELF, "Benötigte Bibliotheken", ", ".join(needed[:40]))
                link = elf.get_section_by_name(".gnu_debuglink")
                if link is not None:
                    r.add(G_ELF, "Debug-Datei", link.data().split(b"\x00")[0].decode("utf-8", "replace"))
                for seg in elf.iter_segments():
                    if seg["p_type"] == "PT_INTERP":
                        r.add(G_ELF, "Lader", seg.get_interp_name())
                self._dwarf(elf, r)
            except (ELFError, ValueError, KeyError, struct.error, IndexError) as e:
                r.add(G_ELF, "Hinweis", f"nicht vollständig lesbar: {e}")
        go_fields(r, go_buildinfo(f.data))
        return r

    @staticmethod
    def _dwarf(elf, r: AnalyzerResult) -> None:
        if not elf.has_dwarf_info():
            return
        dirs: list[str] = []
        producers: Counter = Counter()
        units = 0
        try:
            dw = elf.get_dwarf_info()
            for cu in dw.iter_CUs():
                units += 1
                if units > 400:
                    break
                top = cu.get_top_DIE()
                for key, store in (("DW_AT_comp_dir", dirs),):
                    a = top.attributes.get(key)
                    if a is not None:
                        v = a.value.decode("utf-8", "replace") if isinstance(a.value, bytes) else str(a.value)
                        if v not in store:
                            store.append(v)
                prod = top.attributes.get("DW_AT_producer")
                if prod is not None:
                    v = prod.value.decode("utf-8", "replace") if isinstance(prod.value, bytes) else str(prod.value)
                    producers[v[:300]] += 1
        except Exception as e:  # noqa: BLE001 - pyelftools wirft bei kaputten Debug-Infos Verschiedenes
            r.add(G_ELF, "Hinweis", f"Debug-Infos nicht vollständig lesbar ({type(e).__name__})")
        r.add(G_ELF, "Debug-Infos (DWARF)", f"{fmt.num(units)} Übersetzungseinheit(en)",
              note="enthalten Bauordner und oft die Compiler-Aufrufe")
        for d in dirs[:30]:
            _path_or_text(r, G_ELF, "Bauordner", d, "Ordner, in dem kompiliert wurde")
        for p, _ in producers.most_common(5):
            r.add(G_ELF, "Compiler-Aufruf", p, risk=RISK_INFO, cat=CAT_SOFTWARE)


# --- Mach-O -----------------------------------------------------------------------------------------------------

_CPU = {7: "x86", 0x01000007: "x86_64", 12: "ARM", 0x0100000C: "arm64", 0x0200000C: "arm64_32", 18: "PowerPC"}
_PLATFORM = {1: "macOS", 2: "iOS", 3: "tvOS", 4: "watchOS", 5: "bridgeOS", 6: "Mac Catalyst", 7: "iOS-Simulator",
             11: "visionOS"}


def _ver(v: int) -> str:
    return f"{v >> 16}.{(v >> 8) & 0xFF}.{v & 0xFF}".removesuffix(".0")


def macho_slices(b, size: int) -> list[tuple[int, int]]:
    """(Beginn, Länge) jeder Architektur (Universal-Binärdatei oder einzeln)."""
    magic = bytes(b[:4])
    if magic in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
        n = struct.unpack_from(">I", b, 4)[0]
        wide = magic == b"\xca\xfe\xba\xbf"
        out = []
        for i in range(min(n, 16)):
            if wide:
                _cpu, _sub, off, ln, _al, _res = struct.unpack_from(">iiQQII", b, 8 + 32 * i)
            else:
                _cpu, _sub, off, ln, _al = struct.unpack_from(">iiIII", b, 8 + 20 * i)
            if off + ln <= size:
                out.append((off, ln))
        return out
    return [(0, size)]


def parse_macho(b, start: int, length: int) -> dict:
    res: dict = {"dylibs": [], "rpaths": [], "stabs": []}
    magic = struct.unpack_from("<I", b, start)[0]
    if magic in (0xFEEDFACF, 0xFEEDFACE):
        e = "<"
    elif magic in (0xCFFAEDFE, 0xCEFAEDFE):
        e = ">"
    else:
        return res
    is64 = magic in (0xFEEDFACF, 0xCFFAEDFE)
    cpu, _sub, ftype, ncmds, _sz, _flags = struct.unpack_from(e + "iiIIII", b, start + 4)
    res["cpu"] = _CPU.get(cpu, hex(cpu))
    res["type"] = {1: "Objektdatei", 2: "Programm", 6: "Bibliothek (dylib)", 8: "Bundle"}.get(ftype, str(ftype))
    pos = start + (32 if is64 else 28)
    end = start + length
    for _ in range(min(ncmds, 4096)):
        if pos + 8 > end:
            break
        cmd, size = struct.unpack_from(e + "II", b, pos)
        if size < 8:
            break
        body = bytes(b[pos:pos + size])

        def lc_str(off_field: int) -> str:
            off = struct.unpack_from(e + "I", body, off_field)[0]
            return body[off:].split(b"\x00")[0].decode("utf-8", "replace")

        base = cmd & 0x7FFFFFFF
        if cmd == 0x1B:
            res["uuid"] = body[8:24].hex().upper()
        elif cmd == 0x32:
            platform, minos, sdk, ntools = struct.unpack_from(e + "IIII", body, 8)
            res["platform"] = f"{_PLATFORM.get(platform, platform)} ab {_ver(minos)} (SDK {_ver(sdk)})"
            tools = []
            for i in range(min(ntools, 8)):
                tool, version = struct.unpack_from(e + "II", body, 24 + 8 * i)
                tools.append(f"{ {1: 'clang', 2: 'swift', 3: 'ld'}.get(tool, tool)} {_ver(version)}")
            if tools:
                res["tools"] = ", ".join(tools)
        elif cmd in (0x24, 0x25, 0x2F, 0x30):
            version, sdk = struct.unpack_from(e + "II", body, 8)
            res["platform"] = f"{ {0x24: 'macOS', 0x25: 'iOS', 0x2F: 'tvOS', 0x30: 'watchOS'}[cmd]} ab {_ver(version)}" \
                              f" (SDK {_ver(sdk)})"
        elif cmd == 0x2A:
            v = struct.unpack_from(e + "Q", body, 8)[0]
            res["source_version"] = ".".join(str(x) for x in (v >> 40, (v >> 30) & 0x3FF, (v >> 20) & 0x3FF,
                                                               (v >> 10) & 0x3FF, v & 0x3FF)).rstrip(".0") or "0"
        elif base in (0x0C, 0x18, 0x1F, 0x23) or cmd == 0x0D:
            res["dylibs"].append(lc_str(8))
        elif base == 0x1C:
            res["rpaths"].append(lc_str(8))
        elif cmd == 0x1D:
            off, ln = struct.unpack_from(e + "II", body, 8)
            if start + off + ln <= end:
                res["codesign"] = parse_codesign(bytes(b[start + off:start + off + ln]))
        elif cmd == 0x02:
            symoff, nsyms, stroff, strsize = struct.unpack_from(e + "IIII", body, 8)
            res["stabs"] = _stabs(b, start, symoff, nsyms, stroff, strsize, e, is64, end)
        pos += size
    return res


def _stabs(b, start: int, symoff: int, nsyms: int, stroff: int, strsize: int, e: str, is64: bool,
           end: int) -> list[str]:
    """Quell- und Objektdatei-Pfade aus den Debug-Einträgen (N_SO, N_OSO) der Symboltabelle."""
    out: list[str] = []
    esize = 16 if is64 else 12
    if start + symoff + nsyms * esize > end or start + stroff + strsize > end:
        return out
    strtab = bytes(b[start + stroff:start + stroff + min(strsize, 64 << 20)])
    for i in range(min(nsyms, 500_000)):
        p = start + symoff + i * esize
        strx = struct.unpack_from(e + "I", b, p)[0]
        ntype = b[p + 4]
        if ntype in (0x64, 0x66) and 0 < strx < len(strtab):
            s = strtab[strx:strtab.find(b"\x00", strx)].decode("utf-8", "replace")
            if s and s not in out:
                out.append(s)
                if len(out) >= 300:
                    break
    return out


class MachoDetails:
    name = "Mach-O-Programm"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "macho" and 64 < f.size <= MAX_PROGRAM

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        slices = macho_slices(f.data, f.size)
        if len(slices) > 1:
            r.add(G_MACHO, "Universal-Binärdatei", f"{len(slices)} Architekturen")
        seen_paths: set[str] = set()
        for off, ln in slices:
            try:
                info = parse_macho(f.data, off, ln)
            except (struct.error, IndexError, KeyError) as e:
                r.add(G_MACHO, "Hinweis", f"nicht vollständig lesbar: {e}")
                continue
            pre = f"{info.get('cpu', '?')}: " if len(slices) > 1 else ""
            r.add(G_MACHO, pre + "Art", f"{info.get('type', '?')}, {info.get('cpu', '?')}")
            if info.get("uuid"):
                r.add(G_MACHO, pre + "UUID", info["uuid"], risk=RISK_INFO, cat=CAT_LINK_ID,
                      note="eindeutig pro Bau: verbindet Programm, Absturzberichte und Debug-Dateien")
            for key, label in (("platform", "Plattform"), ("tools", "Werkzeuge"), ("source_version", "Quellversion")):
                if info.get(key):
                    r.add(G_MACHO, pre + label, info[key], risk=RISK_INFO if key == "tools" else "",
                          cat=CAT_SOFTWARE if key == "tools" else "")
            for p in info["rpaths"][:20]:
                _path_or_text(r, G_MACHO, pre + "Suchpfad (rpath)", p)
            own = [d for d in info["dylibs"] if not d.startswith(("/usr/lib/", "/System/", "@rpath/libswift"))]
            for d in own[:30]:
                _path_or_text(r, G_MACHO, pre + "Bibliothek", d)
            if info.get("codesign") is not None:
                codesign_fields(r, info["codesign"], pre)
            for s in info["stabs"]:
                if s.endswith((".o", ".o)")):  # Objektdateien: der Ordner genügt, sonst Dutzende fast gleiche Zeilen
                    s = s.rsplit("/", 1)[0] + "/"
                if s in seen_paths or not s.startswith("/"):
                    continue
                seen_paths.add(s)
                if len(seen_paths) <= 40:
                    _path_or_text(r, G_MACHO, "Bau-Pfad (Debug-Symbole)", s, "Quell- oder Objektdatei beim Bauen")
        go_fields(r, go_buildinfo(f.data))
        return r


# --- Python-Bytecode -------------------------------------------------------------------------------------------

_PYC_MAGIC = [(3360, "3.6"), (3390, "3.7"), (3400, "3.8"), (3420, "3.9"), (3430, "3.10"), (3450, "3.11"),
              (3500, "3.12"), (3550, "3.13"), (3600, "3.14"), (3650, "3.15")]


def pyc_version(magic: int) -> str:
    if magic in (62211, 62218):
        return "2.7"
    out = ""
    for start, ver in _PYC_MAGIC:
        if magic >= start:
            out = ver
    return out or f"unbekannt ({magic})"


class PycDetails:
    name = "Python-Bytecode"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "pyc" and 16 <= f.size <= 64 << 20

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        b = bytes(f.data)
        magic = struct.unpack_from("<H", b, 0)[0]
        r.add(G_PY, "Python-Version", pyc_version(magic), risk=RISK_INFO, cat=CAT_SOFTWARE)
        flags = struct.unpack_from("<I", b, 4)[0] if magic > 3390 else 0
        if flags & 1:
            r.add(G_PY, "Prüfung", "über Prüfsumme der Quelldatei (kein Zeitstempel)")
        else:
            off = 8 if magic > 3390 else 4
            mtime, src_size = struct.unpack_from("<II", b, off)
            if mtime:
                when = dt.datetime.fromtimestamp(mtime, dt.UTC)
                r.add(G_PY, "Quelldatei zuletzt geändert", fmt.date(when.strftime("%Y:%m:%d %H:%M:%S")) + " UTC",
                      risk=RISK_INFO, cat=CAT_TIME)
            if src_size:
                r.add(G_PY, "Größe der Quelldatei", fmt.size(src_size))
        # Texte des Bytecodes; Steuerbytes und ungültiges UTF-8 trennen (sonst hängen sie am Pfad)
        text = re.sub(r"[^\t\x20-\x7e -￯]|�", "\n", b.decode("utf-8", "replace"))
        for p in find_paths(text, 20):
            if p.endswith((".py", ".pyw")) or "/" in p or "\\" in p:
                _path_or_text(r, G_PY, "Pfad der Quelldatei", p, "Ort der .py-Datei beim Übersetzen")
        return r


# --- Java ----------------------------------------------------------------------------------------------------

def class_info(b: bytes) -> dict:
    """Java-Version, Quelldatei (SourceFile) und Pfade aus dem Konstanten-Pool einer .class-Datei."""
    res: dict = {}
    if b[:4] != b"\xca\xfe\xba\xbe" or len(b) < 10:
        return res
    minor, major = struct.unpack_from(">HH", b, 4)
    res["java"] = f"Java {major - 44}" if major >= 49 else f"Java 1.{major - 44}"
    n = struct.unpack_from(">H", b, 8)[0]
    pos = 10
    utf8: dict[int, str] = {}
    i = 1
    while i < n:
        tag = b[pos]
        if tag == 1:
            ln = struct.unpack_from(">H", b, pos + 1)[0]
            utf8[i] = b[pos + 3:pos + 3 + ln].decode("utf-8", "replace")
            pos += 3 + ln
        elif tag in (3, 4, 9, 10, 11, 12, 17, 18):
            pos += 5
        elif tag in (5, 6):
            pos += 9
            i += 1
        elif tag in (7, 8, 16, 19, 20):
            pos += 3
        elif tag == 15:
            pos += 4
        else:
            return res
        i += 1

    def skip_members(p: int) -> int:
        count = struct.unpack_from(">H", b, p)[0]
        p += 2
        for _ in range(count):
            p += 6
            ac = struct.unpack_from(">H", b, p)[0]
            p += 2
            for _ in range(ac):
                p += 6 + struct.unpack_from(">I", b, p + 2)[0]
        return p

    try:
        pos += 6
        ic = struct.unpack_from(">H", b, pos)[0]
        pos += 2 + 2 * ic
        pos = skip_members(pos)
        pos = skip_members(pos)
        ac = struct.unpack_from(">H", b, pos)[0]
        pos += 2
        for _ in range(ac):
            name_idx, ln = struct.unpack_from(">HI", b, pos)
            if utf8.get(name_idx) == "SourceFile":
                res["source"] = utf8.get(struct.unpack_from(">H", b, pos + 6)[0], "")
            pos += 6 + ln
    except struct.error:
        res["broken"] = ["Attributes"]
    res["paths"] = [p for v in utf8.values() for p in find_paths(v, 2) if user_of_path(p) or p.startswith("\\\\")]
    return res


class JavaClass:
    name = "Java-Klasse"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "java_class" and f.size <= 64 << 20

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        info = class_info(bytes(f.data))
        if info.get("java"):
            r.add(G_JAVA, "Übersetzt für", info["java"], risk=RISK_INFO, cat=CAT_SOFTWARE)
        if info.get("source"):
            r.add(G_JAVA, "Quelldatei", info["source"])
        for p in info.get("paths", [])[:20]:
            add_path(r, G_JAVA, "Pfad", p)
        r.unread(G_JAVA, info.get("broken", ()))
        return r


_MANIFEST_KEYS = {"Built-By": ("Gebaut von (Benutzer)", RISK_WARN, CAT_PERSON),
                  "Created-By": ("Erstellt mit", RISK_INFO, CAT_SOFTWARE),
                  "Build-Jdk": ("JDK beim Bauen", RISK_INFO, CAT_SOFTWARE),
                  "Build-Jdk-Spec": ("JDK beim Bauen", RISK_INFO, CAT_SOFTWARE),
                  "Build-Tool": ("Bauwerkzeug", RISK_INFO, CAT_SOFTWARE),
                  "Build-Os": ("Betriebssystem beim Bauen", RISK_INFO, ""),
                  "Build-Host": ("Bau-Rechner", RISK_WARN, CAT_TEXT),
                  "Build-Date": ("Bauzeit", RISK_INFO, CAT_TIME), "Build-Time": ("Bauzeit", RISK_INFO, CAT_TIME),
                  "Bnd-LastModified": ("Bauzeit (bnd)", RISK_INFO, CAT_TIME),
                  "Implementation-Vendor": ("Hersteller", RISK_INFO, ""),
                  "Implementation-Title": ("Titel", "", ""), "Implementation-Version": ("Version", "", ""),
                  "Main-Class": ("Startklasse", "", ""), "Tool": ("Werkzeug", RISK_INFO, CAT_SOFTWARE)}


class ArchivePrograms:
    """JAR/WAR/APK/IPA: MANIFEST.MF, Maven-Daten, Signatur-Zertifikate, Java-Versionen der Klassen."""

    name = "Programm-Archiv"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind in ("jar", "apk", "ipa")

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        try:
            zf = zipfile.ZipFile(f.path)
        except ZIP_ERRORS as e:
            r.add(G_JAVA, "Hinweis", f"nicht lesbar: {e}")
            return r
        with zf:
            infos = [zi for zi in zf.infolist() if not zi.is_dir()]

            broken: list[str] = []
            big: list[str] = []

            def read(zi, limit: int = 8 << 20) -> bytes:
                if zi.file_size > limit:
                    big.append(zi.filename)
                    return b""
                try:
                    return zf.read(zi)
                except ZIP_ERRORS:
                    broken.append(zi.filename)
                    return b""

            for zi in infos:
                name = zi.filename
                if name.upper() == "META-INF/MANIFEST.MF":
                    self._manifest(read(zi).decode("utf-8", "replace"), r)
                elif name.endswith("pom.properties") and name.startswith("META-INF/maven/"):
                    text = read(zi).decode("utf-8", "replace")
                    for line in text.splitlines()[:3]:
                        if line.startswith("#") and re.search(r"\d{4}", line):
                            r.add(G_JAVA, "Maven: gebaut am", line.lstrip("# "), risk=RISK_INFO, cat=CAT_TIME)
                elif re.fullmatch(r"META-INF/[^/]+\.(RSA|DSA|EC)", name, re.I):
                    names = cert_names(read(zi), 24)
                    if names:
                        r.add(G_JAVA, "Signiert von", "; ".join(names), risk=RISK_WARN, cat=CAT_PERSON,
                              note="Zertifikat des Entwicklers (bei Android-Apps oft mit echtem Namen)")
            classes = [zi for zi in infos if zi.filename.endswith(".class")]
            versions: Counter = Counter()
            paths: list[str] = []
            for zi in classes[:300]:
                info = class_info(read(zi, 4 << 20))
                if info.get("broken"):
                    broken.append(zi.filename)
                if info.get("java"):
                    versions[info["java"]] += 1
                paths += [p for p in info.get("paths", []) if p not in paths]
            if versions:
                r.add(G_JAVA, "Klassen", f"{fmt.num(len(classes))}, übersetzt für " +
                      ", ".join(f"{v} ({fmt.num(n)})" for v, n in versions.most_common(3)), risk=RISK_INFO,
                      cat=CAT_SOFTWARE)
            for p in paths[:20]:
                add_path(r, G_JAVA, "Pfad in einer Klasse", p)
            r.unread(G_JAVA, broken)
            r.unread(G_JAVA, big, too_big=True)
        return r

    @staticmethod
    def _manifest(text: str, r: AnalyzerResult) -> None:
        text = re.sub(r"\r?\n ", "", text)  # Fortsetzungszeilen
        for line in text.splitlines():
            key, _, val = line.partition(":")
            val = val.strip()
            if key in _MANIFEST_KEYS and val:
                label, risk, cat = _MANIFEST_KEYS[key]
                if key == "Bnd-LastModified" and val.isdigit():
                    val = fmt.date(dt.datetime.fromtimestamp(int(val) / 1000, dt.UTC).strftime("%Y:%m:%d %H:%M:%S")) + \
                          " UTC"
                r.add(G_JAVA, label, val, risk=risk, cat=cat, key=key,
                      note="Benutzername auf dem Rechner, auf dem gebaut wurde" if key == "Built-By" else "")


# --- WebAssembly ------------------------------------------------------------------------------------------------

def _leb(b: bytes, pos: int) -> tuple[int, int]:
    return _uvarint(b, pos)


def wasm_sections(b: bytes) -> dict:
    res: dict = {"custom": [], "producers": [], "debug": False}
    pos = 8
    while pos < len(b):
        sid = b[pos]
        size, p = _leb(b, pos + 1)
        end = p + size
        if sid == 0:
            n, q = _leb(b, p)
            name = b[q:q + n].decode("utf-8", "replace")
            res["custom"].append(name)
            body = b[q + n:end]
            if name == "producers":
                k, c = _leb(body, 0)
                for _ in range(k):
                    ln, c = _leb(body, c)
                    field = body[c:c + ln].decode("utf-8", "replace")
                    c += ln
                    m, c = _leb(body, c)
                    for _ in range(m):
                        ln, c = _leb(body, c)
                        tool = body[c:c + ln].decode("utf-8", "replace")
                        c += ln
                        ln, c = _leb(body, c)
                        ver = body[c:c + ln].decode("utf-8", "replace")
                        c += ln
                        res["producers"].append(f"{field}: {tool} {ver}".strip())
            elif name in ("sourceMappingURL", "external_debug_info"):
                ln, c = _leb(body, 0)
                res[name] = body[c:c + ln].decode("utf-8", "replace")
            elif name.startswith(".debug_"):
                res["debug"] = True
        pos = end
    return res


class WasmDetails:
    name = "WebAssembly"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "wasm" and f.size <= 256 << 20

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        try:
            info = wasm_sections(bytes(f.data))
        except (ValueError, IndexError) as e:
            r.add(G_WASM, "Hinweis", f"nicht vollständig lesbar: {e}")
            return r
        for p in info["producers"]:
            r.add(G_WASM, "Erzeugt mit", p, risk=RISK_INFO, cat=CAT_SOFTWARE)
        for key, label in (("sourceMappingURL", "Source Map"), ("external_debug_info", "Externe Debug-Datei")):
            if info.get(key):
                _path_or_text(r, G_WASM, label, info[key])
        if info["debug"]:
            r.add(G_WASM, "Debug-Infos (DWARF)", "vorhanden", note="enthalten oft Bauordner (siehe „Lesbare Texte“)")
        if info["custom"]:
            r.add(G_WASM, "Zusatzabschnitte", ", ".join(dict.fromkeys(info["custom"]))[:500])
        return r

