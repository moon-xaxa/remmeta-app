"""Deutsche Reste in englischen Berichten suchen (Phase E, docs/PLAN.md Abschnitt 36).

    python scripts/uebersetzung/berichte_pruefen.py ORDNER_ODER_DATEI …   # nur Dateien, die man zeigen darf

Untersucht die Dateien ohne ExifTool & Co. (deren Felder werden nie übersetzt), übersetzt die Berichte und listet Texte,
in denen Wörter stehen, die nur im deutschen Teil des Katalogs vorkommen. Werte aus den Dateien können darunter sein.
"""

from __future__ import annotations

import functools
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from remmeta import i18n  # noqa: E402

WORD = re.compile(r"[A-Za-zÄÖÜäöüß]{3,}")
RAW_GROUPS = ("Lesbare Texte", "SQLite: Tabellen")  # Namen und Werte stammen fast nur aus der Datei


@functools.cache
def german_words() -> frozenset[str]:
    cat = json.loads((Path(i18n.__file__).parent / "en.json").read_text(encoding="utf-8"))
    words = lambda texts: {w.lower() for t in texts for w in WORD.findall(t)}  # noqa: E731
    return frozenset(words(cat) - words(cat.values()))


def is_german(text: str) -> bool:
    text = re.sub(r"“[^”]*”|„[^“]*“", "", text)  # Werte in Anführungszeichen
    text = " ".join(t for t in text.split() if not re.search(r"[\\/]|\w\.\w|\w_\w", t))  # Pfade, Dateinamen, Kennungen
    return any(w.lower() in german_words() or re.search("[äöüßÄÖÜ]", w) for w in WORD.findall(text))


def texts(node: dict):
    """(Stelle, Text) eines schon übersetzten Berichts aus ``ui.api``, ohne freie Werte aus der Datei."""
    for k in ("label", "origin", "warnings", "errors", "skipped_children"):
        v = node.get(k) or []
        yield from ((k, t) for t in (v if isinstance(v, list) else [v]))
    for group, fields in node.get("groups", {}).items():
        if group.startswith(i18n.ENGINES) or group in RAW_GROUPS:
            continue
        for f in fields:
            yield f"{group}|Name", f["name"]
            yield f"{group}|{f['name']}|Erklärung", f.get("note") or ""
            if f.get("cat", "") not in i18n._FREE_CATS and not (group == "Datei" and f["name"] in ("Name", "Folder")):
                for v in f["value"] if isinstance(f["value"], list) else [f["value"]]:
                    yield f"{group}|{f['name']}", v
    s = node.get("summary") or {}
    for k in ("verdict", "headline"):
        yield k, s.get(k) or ""
    yield from (("Befund", x.get("text") or "") for x in s.get("findings", []))
    for sec in node.get("sections", []):
        yield "Abschnitt", sec["title"]
        yield from (("Abschnitt", p.get("label") or "") for p in sec["parts"])
    for c in node.get("children", []):
        yield from texts(c)


def leftovers(node: dict) -> list[tuple[str, str]]:
    return list(dict.fromkeys((w, t) for w, t in texts(node) if isinstance(t, str) and t and is_german(t)))


def main() -> int:
    from remmeta.inspect import Options
    from remmeta.ui.api import Api, expand_paths

    sys.stdout.reconfigure(encoding="utf-8")
    i18n.set_language("en")
    api, seen = Api(Options(engines=False)), set()
    files = expand_paths(sys.argv[1:])["files"]
    for path in files:
        for where, text in leftovers(json.loads(api.inspect(path)).get("report") or {}):
            pattern = re.sub(r"[\d.,]+", "#", text)
            if pattern not in seen:
                seen.add(pattern)
                print(f"{Path(path).name} | {where} | {text[:300]}")
    print(f"{len(files)} Dateien, {len(seen)} Texte mit deutschen Wörtern")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
