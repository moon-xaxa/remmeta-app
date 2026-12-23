"""Rechtsklick-Menü des Explorers und „Im Ordner zeigen“."""

from __future__ import annotations

import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from remmeta.core import reveal, shellmenu
from remmeta.ui.api import Api

win = pytest.mark.skipif(sys.platform != "win32", reason="nur Windows")


@win
def test_registry_on_off():
    import winreg

    root = rf"Software\remmeta-test-{uuid.uuid4().hex}"
    try:
        assert not shellmenu.enabled(root)
        shellmenu.enable(root)
        assert shellmenu.enabled(root)
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"{root}\Directory\shell\remmeta.clean") as k:
            assert winreg.QueryValueEx(k, "")[0] == "Mit remmeta bereinigen"
            assert Path(winreg.QueryValueEx(k, "Icon")[0]).is_file()
        cmd = winreg.QueryValue(winreg.HKEY_CURRENT_USER, rf"{root}\*\shell\remmeta.inspect\command")
        assert " -P -m remmeta app --bereich anzeigen " in cmd and cmd.endswith('"%1"')
        shellmenu.disable(root)
        assert not shellmenu.enabled(root)
    finally:
        for place in ("*", "Directory"):
            for key in (rf"{root}\{place}\shell", rf"{root}\{place}"):
                try:
                    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
                except OSError:
                    pass
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, root)


@win
def test_many_calls_one_window(tmp_path):
    """12 gleichzeitige Aufrufe wie vom Explorer: genau einer behält alle Dateien. Im Ordner liegt eine fremde json.py."""
    (tmp_path / "json.py").write_text("raise SystemExit('fremdes Modul geladen')", encoding="utf-8")
    name = rf"\\.\pipe\remmeta-test-{uuid.uuid4().hex}"
    code = ("import sys, json; from remmeta.core.shellmenu import gather; "
            "print(json.dumps(gather([sys.argv[1]], 'anzeigen', quiet=2.5, longest=20, name=sys.argv[2])))")

    def call(i: int) -> str:
        r = subprocess.run([sys.executable, "-P", "-c", code, str(tmp_path / f"Bild ä {i:02}.jpg"), name], cwd=tmp_path,
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr
        return r.stdout.strip()

    import json

    with ThreadPoolExecutor(12) as ex:
        results = [json.loads(x) for x in ex.map(call, range(12))]
    kept = [r for r in results if r is not None]
    assert len(kept) == 1 and [Path(p).name for p in kept[0]] == [f"Bild ä {i:02}.jpg" for i in range(12)]


def test_reveal_only_own_copies(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr("remmeta.ui.api.reveal", lambda p: calls.append(p) or True)
    src = tmp_path / "a, b.txt"
    src.write_text("Hallo", encoding="utf-8")
    api = Api()
    assert api.clean_reveal(str(src)) is False and not calls
    import json

    out = json.loads(api.clean_one(str(src), "", 1, {}))["output"]
    assert api.clean_reveal(out) is True and calls == [out]
    assert str(tmp_path) in str(reveal.command(Path(out)))
