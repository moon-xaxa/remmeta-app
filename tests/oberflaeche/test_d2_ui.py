"""D2: Großansicht der Vorschaubilder (Python-Seite) und Aufbau der Seite (Verlauf in allen Bereichen).

Nur ausgedachte Daten, Dateien im Temp-Ordner.
"""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path

from PIL import Image

from remmeta.ui.api import PREVIEW_LARGE, Api
from remmeta.ui.window import build_html


def _jpeg_size(data_url: str) -> tuple[int, int]:
    assert data_url.startswith("data:image/jpeg;base64,")
    return Image.open(io.BytesIO(base64.b64decode(data_url.split(",", 1)[1]))).size


def test_preview_large_only_for_known_files(tmp_path: Path) -> None:
    big = tmp_path / "gross.png"
    Image.new("RGB", (3000, 1500), (40, 120, 200)).save(big)
    api = Api()
    assert api.preview_large("999") == ""  # unbekannt: kein beliebiger Pfad
    rid = json.loads(api.inspect(str(big)))["id"]
    w, h = _jpeg_size(api.preview_large(rid))
    assert (w, h) == (PREVIEW_LARGE, PREVIEW_LARGE // 2)

    out = tmp_path / "aus"
    rep = json.loads(api.clean_one(str(big), "", 1, {"out": str(out)}))
    assert api.clean_preview_large(str(big), str(tmp_path / "fremd.png"), "after") == ""  # nicht bereinigt
    assert _jpeg_size(api.clean_preview_large(str(big), rep["output"], "after"))[0] == PREVIEW_LARGE


def test_page_structure() -> None:
    html = build_html()
    assert '<p id="ansage" class="sr" role="status" aria-live="polite">' in html  # D4: Ansagen für Bildschirmleser
    layout = html[html.index('<div class="layout">'):html.index('<dialog id="lightbox"')]
    # Verlauf, Anzeigen, Bereinigen und Übertragen teilen sich eine Aufteilung (Verlauf in allen Bereichen)
    for part in ('id="file-list"', 'id="main"', 'id="clean"', 'id="transfer"'):
        assert part in layout
    assert "Die Datei wird dabei weder verändert noch" not in html  # Erklärtext im Leerzustand entfällt
    assert "font-src data:" in html and 'url("data:font/ttf;base64,' in html
