"""M6a: Bereich „Bereinigen“ im App-Fenster (Python-Seite und Selbsttest im echten Fenster).

Nur ausgedachte Daten (Canary-Werte), Dateien im Temp-Ordner.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import CANARY, make_png

from remmeta.core.report import to_text
from remmeta.ui.api import Api
from remmeta.ui.window import build_html


def test_api_list_clean_and_text(tmp_path: Path) -> None:
    ordner = tmp_path / "fotos" / "unter"
    ordner.mkdir(parents=True)
    png = make_png(ordner / "a.png", {"Author": CANARY})
    (tmp_path / "fotos" / "notiz.rtf").write_text("{\\rtf1 hallo}", encoding="utf-8")
    api = Api()

    listed = api.clean_list([str(tmp_path / "fotos")])["files"]
    by_name = {f["name"]: f for f in listed}
    assert by_name["a.png"]["supported"] and not by_name["notiz.rtf"]["supported"]
    assert Path(by_name["a.png"]["rel"]) == Path("fotos") / "unter"

    out = tmp_path / "ziel"
    rep = json.loads(api.clean_one(str(png), by_name["a.png"]["rel"], 1, {"out": str(out), "rename": True}))
    assert rep["status"] == "sauber" and rep["status_text"] == "Sauber"
    assert Path(rep["output"]) == out / "fotos" / "unter" / "datei_0001.png"
    assert "PNG:Author" in rep["removed_entries"] and rep["before"]["PNG:Author"] == CANARY
    later = json.loads(api.clean_one(by_name["notiz.rtf"]["path"], "", 2, {}))
    assert later["status"] == "nicht_unterstuetzt"

    text = to_text(api._creports)
    assert "1 von 2 Dateien bereinigt" in text and "datei_0001.png" in text
    api.clean_reset()
    assert api.clean_export("txt") == {"error": "Noch nichts bereinigt"}


def test_html_has_clean_area() -> None:
    html = build_html()
    assert 'data-mode="bereinigen"' in html and 'id="clean"' in html and "remmetaClean" in html


@pytest.mark.skipif(sys.platform not in ("win32", "darwin") or os.environ.get("REMMETA_NO_GUI") == "1",
                    reason="Selbsttest im App-Fenster: nur Windows/macOS mit Bildschirm, aus mit REMMETA_NO_GUI=1")
def test_window_selftest_clean(tmp_path: Path) -> None:
    """Echtes Fenster: Datei hinzufügen, bereinigen, Ergebnis prüfen; seit M6b auch Vorher/Nachher und den
    ausführlichen Vergleich in „Anzeigen“ (Vorschau braucht ein Bild ab 8 Pixeln)."""
    from PIL import Image
    from PIL.PngImagePlugin import PngInfo

    info = PngInfo()
    info.add_text("Author", CANARY)
    png = tmp_path / "bild.png"
    Image.new("RGB", (64, 48), (40, 120, 200)).save(png, pnginfo=info)
    proc = subprocess.run([sys.executable, "-m", "remmeta", "app", "--selbsttest-bereinigen", str(png)],
                          capture_output=True, text=True, encoding="utf-8", timeout=180)
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert proc.returncode == 0 and result["ok"], result
    out = tmp_path / "bild_clean.png"
    assert out.is_file() and CANARY.encode() not in out.read_bytes()
