"""M2: PDF bereinigen (PLAN.md Abschnitt 5.2). Canary-Methode; geprüft werden auch alle entpackten Datenströme."""

from __future__ import annotations

import hashlib
from pathlib import Path

import fixtures_v4 as V4
import pikepdf
import pytest

from remmeta.core.pipeline import CleanOptions, clean_file
from remmeta.core.report import CLEAN, HINTS, SKIPPED, UNSUPPORTED


def _everything(path: Path) -> bytes:
    """Rohbytes, alle entpackten Datenströme und alle Zeichenketten (auch UTF-16) eines PDFs."""
    out = [path.read_bytes()]
    with pikepdf.open(path) as pdf:
        for obj in pdf.objects:
            if isinstance(obj, pikepdf.Stream):
                try:
                    out.append(obj.read_bytes())
                except pikepdf.PdfError:
                    out.append(obj.read_raw_bytes())
            if isinstance(obj, (pikepdf.Dictionary, pikepdf.Stream, pikepdf.Array)):
                out += _strings(obj)
        out += _strings(pdf.trailer)
    return b"\n".join(out)


def _strings(obj, depth: int = 0) -> list[bytes]:
    if isinstance(obj, (pikepdf.String, pikepdf.Name)):
        return [str(obj).encode("utf-8", "replace")]
    if depth > 30 or not isinstance(obj, (pikepdf.Dictionary, pikepdf.Stream, pikepdf.Array)) or (depth and obj.is_indirect):
        return []
    items = list(obj) if isinstance(obj, pikepdf.Array) else [obj.get(k) for k in obj.keys()]
    return [b for x in items for b in _strings(x, depth + 1)]


def test_canary(tmp_path: Path, exiftool) -> None:
    src = V4.pdf_full(tmp_path / "vertrag.pdf")
    before = hashlib.sha256(src.read_bytes()).hexdigest()
    assert b"RMCANARY" in _everything(src)

    rep = clean_file(src, et=exiftool)

    assert rep.status == HINTS, rep.error
    data = _everything(Path(rep.output))
    # Inhalt, der bleibt: Formularwert, Link-Ziele, Schrift- und Ebenennamen
    content = (b"RMCANARY Formularwert", b"RMCANARY versteckt", b"RMCANARY sichtbar", b"RMCANARY_tool", b"RMCanarySans")
    rest = data
    for known in content:
        rest = rest.replace(known, b"")
    assert b"RMCANARY" not in rest, rest[max(0, rest.find(b"RMCANARY") - 60):][:160]
    launch = rb"C:\Users\Max Mustermann\RMCANARY_tool.exe"  # Link-Ziel (Inhalt), steht als Hinweis im Bericht
    assert b"Mustermann" not in data.replace(launch, b"").replace(launch.replace(b"\\", b"\\\\"), b"")
    assert hashlib.sha256(src.read_bytes()).hexdigest() == before
    text = " ".join(rep.removed)
    for part in ("Dokumentangaben", "Frühere Fassungen", "Kommentare", "Signaturen", "Angehängte Dateien", "JavaScript",
                 "PieceInfo", "eingebetteten Bildern"):
        assert part in text, (part, rep.removed)
    assert any("digital signiert" in w for w in rep.warnings)
    with pikepdf.open(rep.output) as pdf, pikepdf.open(src) as old:
        assert len(pdf.pages) == len(old.pages)
        assert "/Info" not in pdf.trailer


def _simple(path: Path, **page) -> Path:
    pdf = pikepdf.new()
    pdf.add_blank_page()
    for k, v in page.items():
        pdf.pages[0].obj["/" + k] = v
    pdf.docinfo["/Author"] = "RMCANARY"
    pdf.save(path)
    return path


def test_clean_and_repeat(tmp_path: Path, exiftool) -> None:
    src = _simple(tmp_path / "a.pdf", RMPrivat=pikepdf.String("RMCANARY"))
    opts = CleanOptions(out_dir=tmp_path / "aus")
    rep = clean_file(src, opts, et=exiftool)
    assert rep.status == CLEAN, (rep.error, rep.warnings)
    assert b"RMCANARY" not in _everything(Path(rep.output))
    assert clean_file(src, opts, et=exiftool).status == SKIPPED
    assert clean_file(Path(rep.output), opts, et=exiftool).status == SKIPPED


def test_visible_annotation_is_named(tmp_path: Path, exiftool) -> None:
    note = pikepdf.Dictionary(Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.FreeText, Rect=[0, 0, 9, 9],
                              Contents=pikepdf.String("RMCANARY"))
    rep = clean_file(_simple(tmp_path / "a.pdf", Annots=pikepdf.Array([note])), et=exiftool)
    assert rep.status == HINTS and any("sichtbare Anmerkung" in w for w in rep.warnings)


def test_alt_text_path(tmp_path: Path, exiftool) -> None:
    src = tmp_path / "a.pdf"
    pdf = pikepdf.new()
    pdf.add_blank_page()
    pdf.Root.StructTreeRoot = pdf.make_indirect(pikepdf.Dictionary(
        Type=pikepdf.Name.StructTreeRoot, K=pikepdf.Dictionary(S=pikepdf.Name.Figure,
                                                               Alt=pikepdf.String(r"C:\Users\Max Mustermann\haus.jpg"))))
    pdf.save(src)
    rep = clean_file(src, et=exiftool)
    assert rep.status == CLEAN, rep.warnings
    data = _everything(Path(rep.output))
    assert b"haus.jpg" in data and b"Mustermann" not in data


@pytest.mark.parametrize("build", [V4.pdf_encrypted])
def test_encrypted_is_unsupported(tmp_path: Path, exiftool, build) -> None:
    rep = clean_file(build(tmp_path / "geheim.pdf"), et=exiftool)
    assert rep.status == UNSUPPORTED and rep.output is None
