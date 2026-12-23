"""Gegenprobe Office/OpenDocument: bereinigte Kopien nach ORDNER schreiben und unabhängig nach Personennamen suchen.

    python scripts/pruefung/office_gegenprobe.py QUELLE ZIELORDNER [--prozesse 6]

Aus jedem Original werden Namen gesammelt (Autor, zuletzt bearbeitet von, Firma, Manager, Kommentar- und
Änderungsautoren). In der Kopie dürfen sie höchstens noch im sichtbaren Text stehen; gemeldet wird jeder Fund in einem
XML-Attribut oder in Beziehungen. Bewusst ohne Code aus ``remmeta.handlers``.
"""

from __future__ import annotations

import argparse
import re
import sys
import zipfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

NAMES = re.compile(r'<(?:dc:creator|cp:lastModifiedBy|Company|Manager|meta:initial-creator)[^>]*>([^<]{3,})<|'
                   r'\b(?:w:|w15:)?(?:author|userName|refreshedBy|userId|displayName)="([^"]{3,})"')
SKIP = {"microsoft", "user", "admin", "owner", "author", "word", "openoffice", "unknown", "test", "http"}


def texts(path: Path) -> dict[str, str]:
    with zipfile.ZipFile(path) as z:
        return {n: z.read(n).decode("utf-8", "replace") for n in z.namelist() if n.lower().endswith((".xml", ".rels", ".vml"))}


def one(job: tuple[str, str]) -> list[str]:
    from remmeta.core.pipeline import CleanOptions, clean_file

    src, out = Path(job[0]), Path(job[1])
    rep = clean_file(src, CleanOptions(out_dir=out))
    if not rep.output:
        return []
    names = {(a or b).strip() for t in texts(src).values() for a, b in NAMES.findall(t)}
    names = {n for n in names if n.lower() not in SKIP and not n.isdigit()}
    found = []
    for part, text in texts(Path(rep.output)).items():
        attrs = " ".join(re.findall(r'"([^"]*)"', text))
        found += [f"{src.name}: {part}: {n!r} im Attribut" for n in names if re.search(rf"(?<!\w){re.escape(n)}(?!\w)", attrs)]
        found += [f"{src.name}: {part}: {m}" for m in re.findall(r'\b[\w:]*(?:rsid\w*|author|userName)="[^"]+"', text)[:2]]
    return found


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("quelle")
    ap.add_argument("ziel")
    ap.add_argument("--prozesse", type=int, default=6)
    a = ap.parse_args()
    ext = {".docx", ".dotx", ".xlsx", ".xltx", ".pptx", ".odt", ".ods", ".odp", ".odg", ".docm", ".xlsm", ".pptm"}
    seen: set[int] = set()
    jobs = []
    for i, f in enumerate(sorted(Path(a.quelle).rglob("*"))):
        if f.suffix.lower() in ext and (h := hash(f.read_bytes())) not in seen:  # doppelte Dateien nur einmal
            seen.add(h)
            jobs.append((str(f), str(Path(a.ziel) / f"{i:05d}")))
    with ProcessPoolExecutor(a.prozesse) as pool:
        found = [x for r in pool.map(one, jobs) for x in r]
    print(f"{len(jobs)} verschiedene Dateien, {len(found)} Funde")
    print("\n".join(found[:40]))


if __name__ == "__main__":
    main()
