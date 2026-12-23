"""M6b: Vorher/Nachher-Vergleich beim Bereinigen (Python-Seite; das Fenster prüft test_m6a.py).

Nur ausgedachte Daten (Canary-Werte), Dateien im Temp-Ordner.
"""

from __future__ import annotations

import json
from pathlib import Path

from conftest import CANARY, make_png
from PIL import Image
from PIL.PngImagePlugin import PngInfo

from remmeta.ui.api import Api
from remmeta.ui.window import build_html


def _png(path: Path) -> Path:
    info = PngInfo()
    info.add_text("Author", CANARY)
    Image.new("RGB", (64, 48), (40, 120, 200)).save(path, pnginfo=info)
    return path


def test_previews_only_for_cleaned_files(tmp_path: Path) -> None:
    png = _png(tmp_path / "a.png")
    api = Api()
    rep = json.loads(api.clean_one(str(png), "", 1, {}))
    assert rep["status"] == "sauber"

    pics = api.clean_previews(rep["source"], rep["output"])
    assert pics["before"].startswith("data:image/jpeg;base64,") and pics["after"].startswith("data:image/jpeg;base64,")
    # Bericht liefert, was die Tabelle braucht: vorher mit Wert, nachher ohne den entfernten Eintrag
    assert rep["before"]["PNG:Author"] == CANARY and "PNG:Author" not in rep["after"]

    # kein beliebiger Pfad: nur Paare aus dem aktuellen Durchlauf
    other = make_png(tmp_path / "b.png", {})
    assert api.clean_previews(str(other), rep["output"]) == {"before": "", "after": ""}
    api.clean_reset()
    assert api.clean_previews(rep["source"], rep["output"]) == {"before": "", "after": ""}


def test_page_has_compare_parts() -> None:
    html = build_html()
    assert "compareFiles" in html and "cl-compare" in html and "clean_previews" in html
