"""Berichte speichern: in allen Bereichen als HTML, JSON und Text; Dateifilter, die pywebview annimmt."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import make_png
from remmeta import i18n
from remmeta.ui.api import Api

CANARY = "RMCANARY <b>fett</b>"
TABLE = {"name": "über/tragen", "title": "Übertragen", "info": [["quelle", "Quelle", "a.jpg"], ["hinweise", "Hinweis", "eins"],
         ["hinweise", "Hinweis", "zwei"]], "columns": [["feld", "Feld"], ["vorher", "Ziel vorher"]], "rows": [["Autor", CANARY]]}


class FakeWindow:
    """Speichern-Dialog ohne Fenster: prüft die Filter wie pywebview und liefert einen Pfad im Temp-Ordner."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def create_file_dialog(self, _kind, save_filename: str = "", file_types=()):
        from webview.util import parse_file_type

        for x in file_types:
            parse_file_type(x)  # ValueError: „… is not a valid file filter“
        return str(self.folder / save_filename)


@pytest.fixture(params=["de", "en"])
def api(request, tmp_path):
    before = i18n.language()
    i18n.set_language(request.param)
    a = Api()
    a._window = FakeWindow(tmp_path)
    yield a
    i18n.set_language(before)


@pytest.mark.parametrize("kind", ["html", "json", "txt"])
def test_save_in_all_areas(api, tmp_path, kind):
    png = make_png(tmp_path / "x.png", {"Author": CANARY})
    rid = json.loads(api.inspect(str(png)))["id"]
    assert json.loads(api.clean_one(str(png), "", 1, {}))["status"] == "sauber"
    for res in (api.export(rid, kind), api.clean_export(kind), api.transfer_export(kind, TABLE)):
        target = Path(res["path"])
        assert target.parent == tmp_path and target.suffix == f".{kind}"
        text = target.read_text(encoding="utf-8")
        if kind == "html":
            assert "RMCANARY &lt;b&gt;" in text and "<b>" not in text and "default-src 'none'" in text
        else:
            assert CANARY in text
        if kind == "json":
            json.loads(text)
    if kind == "json":
        data = json.loads(target.read_text(encoding="utf-8"))
        assert data["hinweise"] == ["eins", "zwei"] and data["zeilen"] == [{"feld": "Autor", "vorher": CANARY}]
