"""V5: Apple-Formate, Programme, Quellcode. Nur ausgedachte Testdaten (Canary-Werte)."""

from __future__ import annotations

import sys

import pytest

import fixtures_v5 as fx
from remmeta.core.detect import detect
from remmeta.inspect import inspect_path
from remmeta.inspect.model import RISK_WARN, Field, Report
from remmeta.inspect.sections import section_of
from remmeta.inspect.sensitive import CAT_HIDDEN, CAT_PATH, CAT_PERSON, CAT_SECRET
from remmeta.inspect.special import applefiles, programs, sourcecode
from remmeta.inspect.summary import summarize

USER = fx.USER


@pytest.fixture(scope="module")
def reports(tmp_path_factory):
    d = tmp_path_factory.mktemp("v5")
    makers = {
        "ds": (fx.ds_store, ".DS_Store"), "bm": (fx.bookmark, "Vertrag.bookmark"),
        "keyed": (fx.keyed_archive_plist, "k.plist"), "prov": (fx.mobileprovision, "dev.mobileprovision"),
        "pages": (fx.iwork, "doc.pages"), "macho": (fx.macho, "prog.dylib"), "elf": (fx.elf, "lib.so"),
        "pyc": (lambda p: fx.pyc(p, d), "tool.pyc"), "jar": (fx.jar, "app.jar"), "wasm": (fx.wasm, "m.wasm"),
        "src": (fx.source_file, "tool.py"), "nb": (fx.notebook, "n.ipynb"), "pkg": (fx.package_json, "package.json"),
        "toml": (fx.pyproject, "pyproject.toml"), "map": (fx.source_map, "app.min.js.map"),
    }
    cache: dict[str, Report] = {}

    def get(name: str) -> Report:
        if name not in cache:
            make, fname = makers[name]
            cache[name] = inspect_path(make(d / fname))
        return cache[name]

    return get


def values(r: Report, group: str) -> list[tuple[str, str]]:
    return [(f.name, str(f.value)) for f in r.groups.get(group, [])]


def field(r: Report, group: str, name: str) -> Field:
    f = r.field(group, name)
    assert f is not None, (group, name, values(r, group))
    return f


def all_text(r: Report) -> str:
    return "\n".join(f"{f.name}={f.value}" for fs in r.groups.values() for f in fs)


# --- Apple -----------------------------------------------------------------------------------------------------

def test_ds_store_names_comment_and_deleted(reports):
    r = reports("ds")
    assert r.kind == "ds_store"
    names = [v for n, v in values(r, applefiles.G_DS) if n == "Name im Ordner"]
    assert names == ["Steuer_Canary_2025.pdf", "Urlaub"]
    gone = field(r, applefiles.G_DS, "Name (gelöschter Eintrag)")
    assert gone.value == "Geheim-Canary.docx" and gone.cat == CAT_HIDDEN
    assert field(r, applefiles.G_DS, "Spotlight-Kommentar zu „Urlaub“").value == "Canary-Notiz!"
    assert any("gelöscht" in w for w in r.warnings)


def test_bookmark_path_volume_user(reports):
    r = reports("bm")
    assert r.kind == "bookmark"
    p = field(r, applefiles.G_BM, "Original-Pfad")
    assert p.value == f"/Users/{USER}/Documents/Vertrag-Canary.pdf" and p.cat == CAT_PATH
    assert field(r, applefiles.G_BM, "Laufwerksname").value == "CanaryDisk"
    assert field(r, applefiles.G_BM, "Erstellt von (Benutzer)").value == USER
    assert field(r, applefiles.G_BM, "Datei erstellt").value.startswith("08.03.2023")


def test_keyed_archive_plist(reports):
    r = reports("keyed")
    texts = {v: f for f in r.groups[applefiles.G_PL] for v in [str(f.value)] if f.name == "Text im Archiv"}
    assert texts[f"/Users/{USER}/Desktop/Notiz.txt"].risk == RISK_WARN
    assert texts["harmlos"].risk == ""


def test_mobileprovision(reports):
    r = reports("prov")
    assert field(r, applefiles.G_PROV, "Team (Entwickler)").value == "Max Canary"
    assert field(r, applefiles.G_PROV, "Geräte-Kennung (UDID)").value == "00008030-CANARY0000000001"


def test_iwork_history_and_iwa_text(reports):
    r = reports("pages")
    assert r.kind == "iwork"
    assert field(r, applefiles.G_IW, "Dokument-ID").value == "CANARY-DOC-0001"
    assert [v for n, v in values(r, applefiles.G_IW) if n == "Bearbeitet mit"] == ["Pages-Canary-1", "Pages-Canary-2"]
    assert field(r, applefiles.G_IW, "Pfad im Dokument").value == f"/Users/{USER}/Pictures/Canary.jpg"
    assert not any(c.name.endswith(".iwa") for c in r.children)  # Datenblöcke nicht als eigene Dateien


def test_snappy_roundtrip_with_copy():
    # Literal „abcd“, dann Kopie (Länge 4, Abstand 4) → „abcdabcd“
    data = bytes([8, 3 << 2]) + b"abcd" + bytes([((4 - 4) << 2) | 1, 4])
    assert applefiles.snappy_decompress(data) == b"abcdabcd"


# --- Programme --------------------------------------------------------------------------------------------------

def test_macho_paths_uuid_and_signature(reports):
    r = reports("macho")
    assert r.kind == "macho"
    g = programs.G_MACHO
    assert field(r, g, "UUID").value == "C0FFEE00" * 4
    assert field(r, g, "Plattform").value == "macOS ab 14.0 (SDK 14.0)"
    paths = [v for n, v in values(r, g) if n == "Bau-Pfad (Debug-Symbole)"]
    assert paths == [f"/Users/{USER}/Projekt/", f"/Users/{USER}/Projekt/build/"]  # Objektdatei → nur Ordner
    assert field(r, g, "Benutzername aus Pfad").value == USER
    assert field(r, applefiles.G_SIGN, "Team-ID").value == "CANARY1234"
    assert field(r, applefiles.G_SIGN, "Kennung").value == "com.canary.app"


def test_elf_comment_and_build_id(reports):
    r = reports("elf")
    assert field(r, programs.G_ELF, "Compiler").value == "GCC: (Canary) 99.1"
    assert field(r, programs.G_ELF, "Build-ID").value.startswith("c0ffee")


def test_pyc_source_path(reports):
    r = reports("pyc")
    assert r.kind == "pyc"
    assert field(r, programs.G_PY, "Pfad der Quelldatei").value == f"C:\\Users\\{USER}\\proj\\tool.py"
    assert field(r, programs.G_PY, "Python-Version").value == f"{sys.version_info.major}.{sys.version_info.minor}"


def test_jar_manifest_and_classes(reports):
    r = reports("jar")
    g = programs.G_JAVA
    built = field(r, g, "Gebaut von (Benutzer)")
    assert built.value == USER and built.cat == CAT_PERSON and built.risk == RISK_WARN
    assert field(r, g, "Klassen").value == "1, übersetzt für Java 17 (1)"
    assert field(r, g, "Pfad in einer Klasse").value == f"C:\\Users\\{USER}\\src\\Canary.java"
    assert field(r, g, "Maven: gebaut am").value.endswith("2026")
    assert not any(c.name.endswith(".class") for c in r.children)


def test_java_class_source_file():
    info = programs.class_info(fx.java_class())
    assert info["java"] == "Java 17" and info["source"] == "Canary.java"


def test_wasm_producers_and_source_map(reports):
    r = reports("wasm")
    assert field(r, programs.G_WASM, "Erzeugt mit").value == "language: Rust 1.99-canary"
    sm = field(r, programs.G_WASM, "Source Map")
    assert sm.risk == RISK_WARN and sm.cat == CAT_PATH


def test_go_buildinfo_parsing():
    mod = "path\texample.invalid/canary\nmod\texample.invalid/canary\t(devel)\t\n" \
          "build\tvcs.revision=c0ffee\nbuild\tvcs.time=2026-12-01T10:00:00Z\n"
    mod_b = bytes(16) + mod.encode() + b"\n" + bytes(16)
    ver = b"go1.99"
    blob = b"\xff Go buildinf:" + bytes([8, 2]) + bytes(16)
    blob += bytes([len(ver)]) + ver + programs_uvarint(len(mod_b)) + mod_b
    info = programs.go_buildinfo(b"xx" + blob)
    assert info["version"] == "go1.99" and "vcs.revision=c0ffee" in info["mod"]
    from remmeta.inspect.model import AnalyzerResult
    res = AnalyzerResult()
    programs.go_fields(res, info)
    got = {f.name: f.value for f in res.groups[programs.G_GO]}
    assert got["Git-Stand"] == "c0ffee" and got["Hauptpaket"] == "example.invalid/canary"
    assert "Ohne -trimpath gebaut" in got


def programs_uvarint(n: int) -> bytes:
    out = bytearray()
    while True:
        c = n & 0x7F
        n >>= 7
        out.append(c | (0x80 if n else 0))
        if not n:
            return bytes(out)


def test_python_exe_is_analyzed():
    r = inspect_path(sys.executable)
    assert programs.G_PE in r.groups or programs.G_MACHO in r.groups or programs.G_ELF in r.groups


# --- Quellcode -------------------------------------------------------------------------------------------------

def test_source_headers_and_internal_hosts(reports):
    r = reports("src")
    g = sourcecode.G_CODE
    assert field(r, g, "Autor (@author)").value.startswith("Max Canary")
    assert field(r, g, "Copyright").value == "2026 Canary GmbH"
    assert field(r, g, "Lizenz (SPDX)").value == "MIT"
    assert field(r, g, "Erzeugt mit").value == "CanaryGen 2.0"
    assert field(r, g, "Name in TODO/FIXME").value == "maxc"
    hosts = [v for n, v in values(r, g) if n == "Interne Adresse"]
    assert "10.20.30.40" in hosts and "db.canary.internal" in hosts


def test_secrets_are_masked_and_placeholders_skipped(reports):
    r = reports("src")
    found = r.groups[sourcecode.G_SECRET]
    labels = [f.name for f in found]
    assert "AWS-Zugangsschlüssel" in labels and "GitHub-Token" in labels and "Privater Schlüssel" in labels
    assert "Zugangsdaten in Adresse" in labels
    assert all(f.cat == CAT_SECRET and f.risk == RISK_WARN for f in found)
    text = all_text(r)
    for secret in (fx.FAKE_AWS, fx.FAKE_GH, fx.FAKE_PW):  # nirgends im Klartext, auch nicht als „E-Mail“
        assert secret not in text, secret
    assert "your-api-key" not in text and "Zeile 7: AKIA… (20 Zeichen)" in [str(f.value) for f in found]
    assert "mögliche Zugangsdaten" in summarize(r).marks
    assert section_of(sourcecode.G_SECRET, found[0], "text") == "personen"


def test_text_structure(reports):
    r = reports("src")
    g = sourcecode.G_TEXT
    assert field(r, g, "Sprache/Format").value == "Python"
    assert field(r, g, "Zeilenenden").value.startswith("gemischt: 2× Windows (CRLF)")
    assert field(r, g, "Einrückung").value == "4 Leerzeichen"


def test_decode_text_variants():
    assert sourcecode.decode_text(b"\xef\xbb\xbfhallo") == ("hallo", "UTF-8 mit BOM")
    assert sourcecode.decode_text("grüß".encode("cp1252"))[1].startswith("Windows-1252")
    assert sourcecode.mask("abcdefghijklmnop") == "abcd… (16 Zeichen)"


def test_notebook(reports):
    r = reports("nb")
    g = sourcecode.G_NB
    assert field(r, g, "Kernel").value == "Python 3 (canary) (python3)"
    assert field(r, g, "Colab-Herkunft").value.startswith("Datei CANARYDRIVEID")
    assert "nicht der Reihe nach" in field(r, g, "Ausführungsreihenfolge").value
    assert field(r, g, "Pfad in Ausgabe von Zelle 1").value == f"C:\\Users\\{USER}\\nb\\run.py"
    assert any(c.name == "ausgabe_zelle2.png" for c in r.children)


def test_project_files(reports):
    pkg = reports("pkg")
    g = sourcecode.G_PROJ
    assert field(pkg, g, "Autor").value == "Max Canary <c@example.invalid>"
    assert field(pkg, g, "Mitwirkende").value == "Erika Canary e@example.invalid"
    assert field(pkg, g, "Paket-Registry").value == "https://npm.canary.internal/"
    toml = reports("toml")
    assert toml.kind == "text"  # „[project]“ ist kein JSON-Array
    assert field(toml, g, "Autoren").value == "Max Canary c@example.invalid"
    assert sourcecode.G_CODE not in toml.groups or toml.field(sourcecode.G_CODE, "Autor") is None


def test_source_map(reports):
    r = reports("map")
    g = sourcecode.G_PROJ
    assert field(r, g, "Source Map").risk == RISK_WARN  # mit Original-Quelltext
    assert field(r, g, "Quellpfad").value == f"file:///C:/Users/{USER}/web/src/app.ts"


def test_detect_ini_section_is_text(tmp_path):
    p = tmp_path / "setup.cfg"
    p.write_text("[metadata]\nname = canary\n", encoding="utf-8")
    assert detect(p).kind == "text"
    q = tmp_path / "data.txt"
    q.write_text('["a", "b"]\n', encoding="utf-8")
    assert detect(q).kind == "json"


def test_url_password_hidden_in_strings(tmp_path):
    p = tmp_path / "conf.txt"
    p.write_text(f"url = https://user:{fx.FAKE_PW}@example.invalid/x\n", encoding="utf-8")
    r = inspect_path(p)
    assert fx.FAKE_PW not in all_text(r)
    assert any("•••@example.invalid" in v for _, v in values(r, "Lesbare Texte"))
