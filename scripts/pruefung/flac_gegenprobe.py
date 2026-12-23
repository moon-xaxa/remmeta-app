"""Gegenprobe des FLAC-Lesers (``handlers/flacblocks.py``) mit echten, von FLAC-Encodern erzeugten Dateien.

Gedacht für die offiziellen Testdateien der IETF-Arbeitsgruppe (github.com/ietf-wg-cellar/flac-test-files, Ordner
``subset``: variable Blockgröße, verschwendete Bits, LPC bis Ordnung 32, Escape-Partitionen, 8–32 Bit, bis 8 Kanäle).
Die Dateien vorher in einen eigenen Ordner laden (nicht ins Projekt).

Aufruf:
    python scripts/pruefung/flac_gegenprobe.py ORDNER

Prüft je Datei: jeder Frame wird über seine Subframes exakt vermessen (Ende = Beginn des nächsten, CRC-16 stimmt),
und Bereinigen mit angehängten Daten behält alle Frames.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from remmeta.handlers import flacblocks as fb


def check(data: bytes) -> str | None:
    blocks, pos = fb._blocks(data, 0)
    info = fb._streaminfo(data, blocks[0][1])
    while pos < len(data):
        head = fb._frame_head(data, pos, info[0])
        if head is None:
            return f"kein Frame-Kopf bei Byte {pos}"
        end = fb._frame_size(data, pos, head[2], head[1], info[4], len(data))
        if end is None or not fb._crc16_ok(data, pos, end):
            return f"Länge des Frames bei Byte {pos} nicht bestimmbar"
        pos = end
    out, _removed, _notes = fb.rebuild(data + b"PK\x03\x04 angehaengte Daten " * 50)
    if fb.frames(out) != data[fb._blocks(data, 0)[1]:]:
        return "Bereinigen mit angehängten Daten verliert oder behält zu viel"
    return None


def main() -> int:
    files = sorted(Path(sys.argv[1]).glob("*.flac"))
    t0, bad = time.time(), 0
    for f in files:
        if problem := check(f.read_bytes()):
            bad += 1
            print(f"{f.name}: {problem}")
    print(f"{len(files)} Dateien, {bad} mit Problemen, {time.time() - t0:.1f} s")
    return 1 if bad or not files else 0


if __name__ == "__main__":
    sys.exit(main())
