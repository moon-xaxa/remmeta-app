"""Bereinigen über viele echte Dateien, parallel: Status zählen, Abstürze und Hinweise sammeln, Wiederholbarkeit prüfen.

    python scripts/pruefung/bereinigen_lauf.py ORDNER … --endung pdf,docx [--prozesse 6] [--grenze SEKUNDEN]

Schreibt nur in einen Temp-Ordner. Jeder Prozess hat sein eigenes ExifTool.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path


def one(path: str) -> tuple[str, str, str, list[str], list[str], float]:
    from remmeta.core.pipeline import CleanOptions, clean_file

    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix="remmeta-lauf-") as td:
        try:
            rep = clean_file(Path(path), CleanOptions(out_dir=Path(td) / "a"))
            notes = list(rep.warnings)
            if rep.ok and rep.output:  # zweites Bereinigen darf kein Byte mehr ändern
                again = clean_file(Path(rep.output), CleanOptions(out_dir=Path(td) / "b"))
                if not again.output or Path(again.output).read_bytes() != Path(rep.output).read_bytes():
                    notes.append("NICHT WIEDERHOLBAR")
            return path, rep.status, rep.error or "", notes, rep.removed, time.time() - t0
        except Exception as e:
            return path, "ABSTURZ", f"{type(e).__name__}: {e}", [], [], time.time() - t0


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("pfade", nargs="+")
    ap.add_argument("--endung", default="pdf")
    ap.add_argument("--prozesse", type=int, default=6)
    ap.add_argument("--grenze", type=float, default=55, help="nach so vielen Sekunden nichts Neues mehr auswerten")
    ap.add_argument("--voll", action="store_true", help="Hinweise je Datei")
    a = ap.parse_args()
    ext = {"." + e for e in a.endung.split(",")}
    files = sorted({str(f) for p in a.pfade for f in ([Path(p)] if Path(p).is_file() else Path(p).rglob("*"))
                    if f.is_file() and f.suffix.lower() in ext})
    status: Counter[str] = Counter()
    notes: Counter[str] = Counter()
    t0, done, slow = time.time(), 0, []
    with ProcessPoolExecutor(a.prozesse) as pool:
        for fut in as_completed([pool.submit(one, f) for f in files]):
            path, st, err, warn, removed, sec = fut.result()
            done += 1
            status[st] += 1
            slow.append((sec, path))
            if err:
                print(f"{st}: {Path(path).name}: {err[:200]}")
            for w in warn:
                notes[w[:110]] += 1
                if a.voll or w == "NICHT WIEDERHOLBAR":
                    print(f"  {Path(path).name}: {w[:300]}")
            if time.time() - t0 > a.grenze:
                pool.shutdown(wait=False, cancel_futures=True)
                break
    print(f"\n{done} von {len(files)} Dateien in {time.time() - t0:.0f} s: {dict(status)}")
    for w, n in notes.most_common(25):
        print(f"{n:4} × {w}")
    print("langsamste:", [(round(s, 1), Path(p).name) for s, p in sorted(slow, reverse=True)[:4]])


if __name__ == "__main__":
    main()
