"""M5c: Textdateien bereinigen, unsichtbare Zeichen entfernen (PLAN.md Abschnitt 5.8)."""

from __future__ import annotations

import json

import pytest

from remmeta.core import invisible
from remmeta.core.pipeline import CleanOptions, clean_file
from remmeta.core.report import CLEAN, HINTS, SKIPPED

TAGGED = "".join(chr(0xE0000 + ord(c)) for c in "RMCANARY")
SMUGGLED = "".join(chr(0xFE00 + b) if b < 16 else chr(0xE0100 + b - 16) for b in b"RMCANARY")


@pytest.mark.parametrize("dirty, clean", [
    ("Ha\u200bllo\u2060 Wel\u00adt\ufeff!", "Hallo Welt!"),
    ("Auf\u200clage a\u200db", "Auflage ab"),
    ("links\u202erechts\u202c", "linksrechts"),
    (f"Text{TAGGED} weiter", "Text weiter"),
    (f"😀{SMUGGLED}!", "😀!"),
    ("a\ufe0fb", "ab"),
])
def test_removed(dirty, clean):
    assert invisible.strip(dirty)[0] == clean


@pytest.mark.parametrize("text", [
    "👨‍👩‍👧 ❤️‍🔥 👩🏽‍💻 1️⃣ ☺️ ℹ️ 🏴\U000e0067\U000e0062\U000e0073\U000e0063\U000e0074\U000e007f",  # Emojis, Schottland
    "می‌خواهم क्‍ष", "葛\U000e0100", "שלום\u200f!", "\ufeffAnfang", "z.\u202fB. 100\u00a0€", "Grüße\r\n\tTab",
])
def test_kept(text):
    assert invisible.strip(text)[0] == text


def test_hidden_message():
    assert invisible.strip(f"a{TAGGED}")[1].messages == ["RMCANARY"]
    assert invisible.strip(f"😀{SMUGGLED}")[1].messages == ["RMCANARY"]


def test_json_escapes():
    raw = r'{"a": "x\u200b\u2060y", "b": "\\u200b", "c": "\\\u200bz"}'
    assert json.loads(invisible.strip(raw, json=True)[0]) == {"a": "xy", "b": r"\u200b", "c": "\\z"}


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_file(tmp_path, exiftool, encoding):
    src = tmp_path / "notiz.txt"
    raw = f"Zeile 1\u200b\r\nZeile{TAGGED} 2\r\n".encode(encoding)
    src.write_bytes(raw)
    rep = clean_file(src, et=exiftool)
    assert rep.status == CLEAN, rep.warnings
    assert (tmp_path / "notiz_clean.txt").read_bytes() == "Zeile 1\r\nZeile 2\r\n".encode(encoding)
    assert any("RMCANARY" in x for x in rep.removed)
    assert src.read_bytes() == raw
    assert clean_file(src, et=exiftool).status == SKIPPED


def test_other_encoding_and_hints(tmp_path, exiftool):
    src = tmp_path / "alt.csv"
    raw = "Größe;Pfad\r\n1;C:\\Users\\RMCANARY\\x\r\n".encode("cp1252")
    src.write_bytes(raw)
    rep = clean_file(src, CleanOptions(rename=True), et=exiftool)
    assert rep.status == HINTS and "Dateipfade" in rep.warnings[0]
    assert (tmp_path / "datei_0001.csv").read_bytes() == raw


def test_json_is_content(tmp_path, exiftool):
    src = tmp_path / "daten.json"
    src.write_text('{"Author": "Inhalt", "GPSLatitude": 1}', encoding="utf-8")
    rep = clean_file(src, et=exiftool)
    assert rep.status == CLEAN and not rep.residual and not rep.after


def test_notebook(tmp_path, exiftool):
    nb = {"nbformat": 4, "nbformat_minor": 5, "metadata": {"kernelspec": {"name": "python3"}, "authors": [{"name": "RMCANARY"}]},
          "cells": [{"cell_type": "code", "metadata": {"tags": ["a"], "executionInfo": {"user": {"displayName": "RMCANARY"}}},
                     "source": ["print('ä')"], "outputs": [], "execution_count": 1}]}
    src = tmp_path / "x.ipynb"
    src.write_text(json.dumps(nb), encoding="utf-8")
    rep = clean_file(src, et=exiftool)
    out = (tmp_path / "x_clean.ipynb").read_text(encoding="utf-8")
    assert rep.status == CLEAN and "RMCANARY" not in out
    assert json.loads(out)["cells"][0]["metadata"] == {"tags": ["a"]} and json.loads(out)["cells"][0]["source"] == ["print('ä')"]
    assert clean_file(src, et=exiftool).status == SKIPPED


@pytest.mark.parametrize("name, data", [
    ("a.txt", "Hal\u00adlo Welt, ".encode() + b"sch\xf6n"),  # gemischte Kodierung, unsichtbares Trennzeichen
    ("b.txt", "Hal\u200blo".encode("utf-16") + b"x"),  # halbes Zeichen am Ende
    ("c.ipynb", b'{"cells": [{"metadata": {"executionInfo": {"user": "RMCANARY"}}}'),  # abgeschnitten
    ("d.ipynb", b'{"nbformat": 3, "worksheets": [{"cells": [{"metadata": {"user": "RMCANARY"}}]}]}'),  # alter Aufbau
])
def test_unchecked_is_never_clean(tmp_path, exiftool, name, data):
    (tmp_path / name).write_bytes(data)
    rep = clean_file(tmp_path / name, et=exiftool)
    assert rep.status == HINTS and any("beschädigt" in w or "nicht geprüft" in w for w in rep.warnings)


def test_windows_1252_has_no_hint(tmp_path, exiftool):
    (tmp_path / "a.txt").write_bytes("Grüße aus Győr".encode("cp1250"))
    assert clean_file(tmp_path / "a.txt", et=exiftool).status == CLEAN
