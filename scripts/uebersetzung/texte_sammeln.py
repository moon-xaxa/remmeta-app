"""Deutsche Texte aus dem Python-Quellcode sammeln, die noch nicht übersetzt sind (Phase E, docs/PLAN.md Abschnitt 33).

    python scripts/uebersetzung/texte_sammeln.py                       # Zahl fehlender Texte je Datei
    python scripts/uebersetzung/texte_sammeln.py inspect/summary.py …  # fehlende Texte dieser Dateien, nummeriert
    python scripts/uebersetzung/texte_sammeln.py --uebernehmen NEU.txt LISTE.txt   # Zeilen „Nummer|English“ eintragen
                                                                       # (LISTE.txt = gespeicherte Ausgabe von oben)

Vorlagen: f-Strings und mit ``+`` zusammengesetzte Texte werden zu „{0} Bytes vor dem {1}“ (Nummer = Reihenfolge).
``{0:klein}`` im englischen Text schreibt die eingesetzten Begriffe klein (mitten im Satz). Nummern, die in NEU.txt
fehlen, gelten als „bewusst nicht übersetzen“ (Fachbegriffe, Logik; stehen dann in ``en_ignoriert.txt``).
"""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "src" / "remmeta"
CATALOG = ROOT / "i18n" / "en.json"
IGNORE = Path(__file__).with_name("en_ignoriert.txt")
WORD = re.compile(r"[A-Za-zÄÖÜäöüß]{3,}")
GERMAN = re.compile(r"[-/][A-ZÄÖÜ][a-zäöüß]{2,}|-komprimiert|[äöüßÄÖÜ„“]|^[A-ZÄÖÜ][a-zäöüß]+(?:-[A-Za-zÄÖÜäöüß]+)*$|[A-Za-zäöüß]{2,}[ :]|[ (][A-Za-zäöüß]{3,}")
CODE = re.compile(r"(?!^[A-ZÄÖÜ]\w+(?:/[A-ZÄÖÜ]\w+)+(?:-[A-ZÄÖÜ][a-zäöüß]+)?$)(?:"
                  r"\\[bdswA-Z]|\(\?|\[\^|^[\w./%-]*[_/\\][\w./%{}-]*$|^--|^[a-z]+$|^\.|^https?:|^SELECT |^PRAGMA |^<|\{\{|;\w+:)")


def _parts(node: ast.AST) -> list | None:
    """Text als Liste aus Zeichenketten und None (Platzhalter); None = kein zusammengesetzter Text."""
    if isinstance(node, ast.Constant):
        return [node.value] if isinstance(node.value, str) else [None]
    if isinstance(node, ast.JoinedStr):
        return [v.value if isinstance(v, ast.Constant) else None for v in node.values]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return (_parts(node.left) or [None]) + (_parts(node.right) or [None])
    return [None]


def template(node: ast.AST) -> str | None:
    parts = _parts(node) or []
    if not any(isinstance(p, str) for p in parts):
        return None
    out, n, last = "", 0, False
    for p in parts:
        if p is None:
            if not last:  # zwei Platzhalter nebeneinander sind einer
                out += f"{{{n}}}"
                n += 1
            last = True
        elif p:
            out += p
            last = False
    return out


def collect(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    skip: set[int] = set()
    out: list[str] = []

    def visit(node: ast.AST) -> None:
        body = getattr(node, "body", None)
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.ClassDef)) and body and isinstance(body[0], ast.Expr) \
                and isinstance(body[0].value, ast.Constant):
            skip.add(id(body[0].value))
        if isinstance(node, ast.Call) and ast.unparse(node.func).startswith("re."):
            return
        if isinstance(node, ast.Compare):  # Vergleiche sind Logik, keine Anzeige
            return
        if isinstance(node, (ast.Constant, ast.JoinedStr, ast.BinOp)) and id(node) not in skip:
            t = template(node)
            if t is not None:
                out.append(t)
                stack = [node]
                while stack:  # nur in die Platzhalter hinein, die Textteile sind schon in der Vorlage
                    n = stack.pop()
                    if isinstance(n, ast.JoinedStr):
                        for v in n.values:
                            if isinstance(v, ast.FormattedValue):
                                visit(v.value)
                    elif isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
                        stack += [n.left, n.right]
                    elif not isinstance(n, ast.Constant):
                        visit(n)
                return
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(tree)
    seen: dict[str, None] = {}
    for t in out:
        plain = re.sub(r"\{\d+\}", "", t)
        if WORD.search(plain) and GERMAN.search(plain) and not CODE.search(t):
            seen.setdefault(t.strip("\n"))
    return list(seen)


def ignored() -> set[str]:
    return set(json.loads(x) for x in IGNORE.read_text(encoding="utf-8").splitlines() if x) if IGNORE.exists() else set()


def missing(names: list[str]) -> list[str]:
    have = json.loads(CATALOG.read_text(encoding="utf-8")) if CATALOG.exists() else {}
    skip = ignored()
    out: dict[str, None] = {}
    for n in names:
        for t in collect(ROOT / n):
            if t not in have and t not in skip:
                out.setdefault(t)
    return list(out)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    args = sys.argv[1:]
    if args[:1] == ["--uebernehmen"]:
        return take_over(Path(args[1]), Path(args[2]))
    if not args:
        total = 0
        for f in sorted(ROOT.rglob("*.py")):
            n = len(missing([str(f.relative_to(ROOT))]))
            total += n
            if n:
                print(f"{n:5}  {f.relative_to(ROOT).as_posix()}")
        print(f"{total:5}  gesamt")
        return 0
    for i, text in enumerate(missing(args)):
        print(f"{i}|{text}".replace("\n", "\\n"))
    return 0


def take_over(new: Path, listing: Path) -> int:
    def read(p: Path) -> dict[int, str]:
        lines = [x.split("|", 1) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
        return {int(n): text.replace("\\n", "\n") for n, text in lines}

    texts, english = read(listing), read(new)
    have = json.loads(CATALOG.read_text(encoding="utf-8")) if CATALOG.exists() else {}
    skip = ignored()
    for num, de in texts.items():
        en = english.get(num)
        if en is None:
            skip.add(de)
            continue
        a, b = (sorted(set(re.findall(r"\{(\w+)", x))) for x in (de, en))
        if a != b or (de[:1] == " ") != (en[:1] == " "):
            print(f"Platzhalter oder Leerzeichen verschieden: {de!r} -> {en!r}")
            return 1
        have[de] = en
    skip -= set(have)
    CATALOG.write_text(json.dumps(dict(sorted(have.items())), ensure_ascii=False, indent=0) + "\n", encoding="utf-8")
    IGNORE.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in sorted(skip)), encoding="utf-8")
    print(f"{len(english)} eingetragen, {len(texts) - len(english)} nicht zu übersetzen; Katalog: {len(have)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
