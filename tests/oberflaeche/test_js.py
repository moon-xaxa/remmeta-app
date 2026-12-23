"""Tests der Oberfläche in JavaScript (``js/*.test.mjs``) mit Node, ohne Browser und ohne Pakete."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")


@pytest.mark.skipif(not NODE, reason="Node ist nicht installiert")
def test_javascript():
    tests = sorted(str(p) for p in (Path(__file__).parent / "js").glob("*.test.mjs"))
    p = subprocess.run([NODE, "--test", *tests], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert tests and p.returncode == 0, p.stdout[-4000:] + p.stderr[-2000:]
