"""Texte der Oberfläche (index.html, ``t("…")`` in den Skripten) sammeln, die in ``ui_en.json`` fehlen.

    python scripts/uebersetzung/oberflaeche_sammeln.py      # fehlende und überflüssige Einträge auflisten
"""

from __future__ import annotations

import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "remmeta"
STATIC = SRC / "ui" / "static"
LIT = r'"(?:[^"\\]|\\.)*"(?:\s*\+\s*"(?:[^"\\]|\\.)*")*'
# Texte, die als Konstanten gespeichert und erst beim Anzeigen mit t(variable) übersetzt werden
CONSTANTS = [("app.js", r"const ERRORS = \[(.*?)\n  \];"), ("app.js", r"const HEX_INFO = \[(.*?)\n  \];"),
             ("clean.js", r"const STATUS = \{(.*?)\n  \};")]


def _join(src: str) -> str:
    return "".join(json.loads(x) for x in re.findall(r'"(?:[^"\\]|\\.)*"', src))


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.texts: list[str] = []
        self.body = self.skip = False

    def handle_starttag(self, tag, attrs):
        self.body |= tag == "body"
        self.skip = tag in ("script", "style")
        if self.body:
            self.texts += [v for k, v in attrs if k in ("title", "aria-label", "placeholder") and v]

    def handle_endtag(self, tag):
        self.skip = False

    def handle_data(self, data):
        if self.body and not self.skip:
            self.texts.append(data)


def used() -> list[str]:
    page = _Page()
    page.feed((STATIC / "index.html").read_text(encoding="utf-8"))
    out = [re.sub(r"\s+", " ", x).strip() for x in page.texts]
    js = {n: (STATIC / n).read_text(encoding="utf-8") for n in ("app.js", "clean.js", "transfer.js", "viele.js")}
    for text in js.values():
        out += [_join(m) for m in re.findall(r"\bt\(\s*(" + LIT + ")", text)]
        for m in re.findall(r"noteAction\(.*\);|noteDone\(f, \"[^\"]*\"\)", text):
            out += re.findall(r'"([^"]*)"', m)
    for name, pat in CONSTANTS:
        out += [_join(x) for x in re.findall(LIT, re.search(pat, js[name], re.S).group(1))]
    skip = re.compile(r"^(\W*|st-\w+|dim|System|Deutsch|English|remmeta|Version __VERSION__)$")
    return list(dict.fromkeys(x for x in out if re.search(r"[^\W\d_]", x) and not skip.match(x)))


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    texts = used()
    path = SRC / "i18n" / "ui_en.json"
    have = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    missing = [x for x in texts if x not in have]
    for x in missing:
        print("fehlt:", json.dumps(x, ensure_ascii=False))
    for x in have:
        if x not in texts:
            print("unbenutzt:", json.dumps(x, ensure_ascii=False))
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
