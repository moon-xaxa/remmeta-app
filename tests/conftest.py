"""Gemeinsame Test-Hilfen. Nur ausgedachte Daten (Canary-Werte), nie echte Dateien oder Namen.

Aufbau: Tests nach Bereich in ``anzeigen/``, ``bereinigen/``, ``uebertragen/``, ``oberflaeche/`` und ``werkzeuge/``;
die Testdatei-Bauer (``make_fixtures``, ``fixtures_*``) und die Beispieldatei liegen in ``fixtures/``. Alle diese
Ordner werden hier importierbar gemacht: einige Tests nutzen Hilfen aus Tests eines anderen Bereichs (z. B.
``test_u4b`` aus ``bereinigen/test_m3b2``), und so läuft auch ein einzelner Bereich (``pytest tests/uebertragen``).
"""

from __future__ import annotations

import os
import struct
import sys
import tempfile
import zlib
from pathlib import Path

import pytest

# Tests prüfen die deutschen Texte und dürfen die echten Einstellungen des Nutzers weder lesen noch ändern
os.environ["REMMETA_LANG"] = "de"
os.environ["REMMETA_CONFIG_DIR"] = tempfile.mkdtemp(prefix="remmeta-test-")

TESTS_DIR = Path(__file__).resolve().parent
FIXTURES_DIR = TESTS_DIR / "fixtures"
AREAS = ("anzeigen", "bereinigen", "uebertragen", "oberflaeche", "werkzeuge")
for _d in (FIXTURES_DIR, *(TESTS_DIR / n for n in AREAS)):
    if str(_d) not in sys.path:
        sys.path.insert(0, str(_d))

from remmeta.core.exiftool import ExifTool  # noqa: E402

# Selbsttests im echten Fenster brauchen einen Bildschirm
needs_window = pytest.mark.skipif(
    os.environ.get("REMMETA_NO_GUI") == "1" or
    sys.platform == "linux" and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    reason="Selbsttest im App-Fenster: braucht einen Bildschirm, aus mit REMMETA_NO_GUI=1")

CANARY = "RMCANARY_AUTHOR_Max_Mustermann"
UNICODE_NAME = "Bild äöü ß 日本語 €.png"


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def make_png(path: Path, text: dict[str, str] | None = None) -> Path:
    """Minimales 1×1-PNG (RGB), optional mit tEXt-Chunks."""
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\xff\x00\x00")
    chunks = [_chunk(b"IHDR", ihdr)]
    for key, value in (text or {}).items():
        chunks.append(_chunk(b"tEXt", key.encode("latin-1") + b"\x00" + value.encode("latin-1")))
    chunks += [_chunk(b"IDAT", idat), _chunk(b"IEND", b"")]
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"".join(chunks))
    return path


@pytest.fixture
def canary_png(tmp_path: Path) -> Path:
    return make_png(tmp_path / UNICODE_NAME, {"Author": CANARY, "Comment": "RMCANARY_COMMENT"})


@pytest.fixture(scope="session")
def exiftool():
    with ExifTool(timeout=30) as et:
        yield et
