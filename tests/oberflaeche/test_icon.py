"""Programmsymbol: Dateien vorhanden, in der Seite eingebettet, dem Fenster mitgegeben."""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image

from remmeta.ui.window import ICONS, build_html, window_icon


def test_icon_files():
    with Image.open(ICONS / "remmeta.ico") as ico:
        assert {(16, 16), (32, 32), (48, 48), (256, 256)} <= ico.info["sizes"]
    with Image.open(ICONS / "remmeta.png") as png:
        assert png.size == (256, 256)
    icon = window_icon()
    assert icon is None if sys.platform == "darwin" else Path(icon).is_file()


def test_icon_in_page():
    html = build_html()
    assert "__ICON__" not in html and '<svg aria-hidden="true" xmlns' in html
