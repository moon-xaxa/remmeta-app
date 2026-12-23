"""Übersetzung der Ausgaben (Phase E, docs/PLAN.md Abschnitt 33).

Deutsch ist die feste interne Sprache: Gruppennamen, Kategorien und Warnungen steuern an vielen Stellen die Logik.
Übersetzt wird deshalb erst an der Grenze zur Anzeige (App, Kommandozeile, HTML-Export) mit ``tr()``:

* ``en.json``: deutscher Text → englischer Text, auch Vorlagen mit Platzhaltern (``"{0} Bytes vor dem {1}"``).
  Fehlt ein Text, erscheint er deutsch; ``scripts/uebersetzung/texte_sammeln.py`` listet die Lücken.
* ``ui_en.json``: Texte der Oberfläche (HTML/JS), dort übersetzt ``t()`` in ``app.js``.

Werte aus Dateien dürfen nie verändert werden: Felder von ExifTool, MediaInfo und ffprobe und alle Felder mit freiem
Text (Person, Titel, Pfad …) bleiben unberührt, ebenso Platzhalter in Anführungszeichen.
"""

from __future__ import annotations

import functools
import json
import os
import re
import sys
from importlib import resources
from typing import Any

LANGUAGES = ("de", "en")
_lang = "de"

ENGINES = ("ExifTool: ", "MediaInfo: ", "ffprobe: ")
# Kategorien (inspect/sensitive.py), deren Werte frei aus der Datei stammen
_FREE_CATS = {"Person", "Text", "Pfad", "Geheimnis", "Versteckt", "KI-Prompt"}
# Eckdaten der Zusammenfassung mit Werten aus der Datei
_FREE_FACTS = {"Personen", "Texte", "Software", "Seriennummer/Kennung", "Heruntergeladen von", "Käufer (iTunes)",
               "Gesendet mit", "IP-Adresse des Absenders"}


def system_language() -> str:
    """Sprache der Systemoberfläche: „de“ oder (für alle anderen) „en“."""
    code = ""
    try:
        if sys.platform == "win32":
            import ctypes

            return "de" if ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF == 0x07 else "en"
        if sys.platform == "darwin":  # als App gestartet sind LANG und Co. leer
            import subprocess

            out = subprocess.run(["/usr/bin/defaults", "read", "-g", "AppleLanguages"], capture_output=True, text=True,
                                 timeout=5).stdout
            m = re.search(r'"?([a-z]{2})', out)
            code = m.group(1) if m else ""
    except (OSError, AttributeError, ValueError):
        pass
    except Exception:  # noqa: BLE001 - die Sprache darf den Start nie verhindern
        pass
    code = code or next((os.environ[k] for k in ("LC_ALL", "LC_MESSAGES", "LANG") if os.environ.get(k)), "")
    return "de" if code.lower().startswith("de") else "en"


def set_language(code: str) -> str:
    """„de“, „en“ oder „system“; gibt die tatsächlich gewählte Sprache zurück."""
    global _lang
    _lang = code if code in LANGUAGES else system_language()
    return _lang


def language() -> str:
    return _lang


def ui_catalog() -> dict[str, str]:
    return json.loads((resources.files(__name__) / "ui_en.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------------------------------------------
# Katalog

_HOLE = re.compile(r"\{(\w+)\}")
_FILL = re.compile(r"\{(\w+)(:klein)?\}")  # im englischen Text; „:klein“: Begriffe mitten im Satz klein schreiben


def lower_terms(text: str) -> str:
    """„Location, Names and AI prompt“ → „location, names and AI prompt“."""
    return re.sub(r"(^|, | and )([A-Z])(?=[a-z])", lambda m: m.group(1) + m.group(2).lower(), text)


_LETTER = r"[^\W\d_]"
_IDENTIFIER = re.compile(r"\w[./_\\]\w")
_COUNT = re.compile(r"([\d.,]+×?) (.+)", re.S)


def _neutral(text: str) -> bool:
    """Enthält keine übersetzbaren Wörter: nur Zahlen, kurze Kürzel, GROSSBUCHSTABEN, Bezeichner („arm64“, „icnV“,
    „bericht.pdf“, „IPM.Contact“)."""
    return not any(re.search(_LETTER + "{3,}", t) and not (t.isupper() or re.search(r"\d|[a-z][A-Z]", t) or _IDENTIFIER.search(t))
                   for t in re.findall(r"[\w.\-/\\]+", text))


def _split(text: str, sep: str) -> list[str]:
    """Wie ``str.split``, aber nicht innerhalb von Klammern."""
    if "(" not in text or text.count("(") != text.count(")"):
        return text.split(sep)
    out, depth = [""], 0
    for part in re.split(f"({re.escape(sep)})", text):
        if part == sep and depth == 0:
            out.append("")
        else:
            out[-1] += part
            depth += part.count("(") - part.count(")")
    return out


def _last_bracket(text: str) -> int:
    """Stelle von „ (…)“ am Textende, auch bei „A (B (C))“; 0, wenn es keine gibt."""
    if not text.endswith(")"):
        return 0
    depth = 0
    for i in range(len(text) - 1, 0, -1):
        depth += (text[i] == ")") - (text[i] == "(")
        if depth == 0:
            return i - 1 if text[i - 1] == " " else 0
    return 0


def _pattern(lits: list[str]) -> str:
    """Muster einer Vorlage. Ein Platzhalter direkt an einem Wort darf das Wort nicht verlängern („{0} Einträge{1}“
    passt nicht auf „3 Einträgen“)."""
    pat = re.escape(lits[0])
    for before, after in zip(lits, lits[1:]):
        glued = f"(?!{_LETTER})" if re.search(_LETTER + "{3,}$", before) else ""
        pat += f"{glued}(.*?)" + (f"(?<!{_LETTER})" if re.match(_LETTER, after) else "") + re.escape(after)
    return pat


class _Catalog:
    def __init__(self, entries: dict[str, str]):
        self.memo: dict[tuple[str, int], str | None] = {}
        self.exact = {k: v for k, v in entries.items() if not _HOLE.search(k)}
        self.templates: list[tuple] = []
        self.short: list[tuple] = []  # sehr allgemeine wie „{0} bis {1}“
        for de, en in entries.items():
            pieces = _HOLE.split(de)  # Text, Nummer, Text, Nummer, …
            if len(pieces) == 1:
                continue
            lits, nums = pieces[0::2], pieces[1::2]
            pat = _pattern(lits)
            # Platzhalter in Anführungszeichen ist ein Name oder Wert aus der Datei: nicht übersetzen
            quoted = {n for n, before in zip(nums, lits) if before.endswith(("„", "'", '"', "»"))}
            short = sum(map(len, lits)) < 8 and not re.search(r"[^\W\d_]{5,}", de)
            (self.short if short else self.templates).append(
                (sum(map(len, lits)), max(lits, key=len), re.compile(pat, re.S), nums, quoted, en))
        self.templates.sort(key=lambda x: -x[0])
        self.short.sort(key=lambda x: -x[0])
        # Angehängte Stücke („ (Verhältnis {0} : 1)“): (feste Zeichen, Muster, darf hinter Unbekanntem stehen)
        self.tails: list[tuple] = []
        for de in entries:
            if re.match(r"[ ,;]", de) and re.search(_LETTER + "{3,}", _HOLE.sub("", de)):
                lits = _HOLE.split(de)[0::2]
                strong = len(re.findall(_LETTER, "".join(lits))) >= 12
                self.tails.append((max(lits, key=len), re.compile(f"(.+?)({_pattern(lits)})", re.S), strong, sum(map(len, lits))))
        self.tails.sort(key=lambda x: -x[3])

    def lookup(self, text: str, depth: int = 0) -> str | None:
        """Übersetzung oder None, wenn der Text unbekannt ist."""
        hit = self.exact.get(text)
        if hit is not None:
            return hit
        if depth > 6 or len(text) > 4000:
            return None
        key = (text, depth)  # beim Zerlegen kommen dieselben Stücke sehr oft wieder
        if key not in self.memo:
            if len(self.memo) > 50_000:
                self.memo.clear()
            self.memo[key] = self._search(text, depth)
        return self.memo[key]

    def _search(self, text: str, depth: int) -> str | None:
        if depth and (m := re.fullmatch(r"„([^„“]*)“", text)):
            return f"“{m.group(1)}”"  # Wert aus der Datei in Anführungszeichen: nur die Zeichen anpassen
        core = text.strip()
        if core != text and core:
            hit = self.lookup(core, depth + 1)
            if hit is not None:
                return text.replace(core, hit, 1)
        if depth and (m := re.fullmatch(r"\(([^()]*)\)|(.*\w)[:;,]", text, re.S)):  # „(Text)“, „Text:“
            inner = m.group(1) or m.group(2)
            hit = self.lookup(inner, depth + 1) if inner else None
            if hit is not None:
                return text.replace(inner, hit, 1)
        # Kurze Vorlagen wie „{0} bis {1}“ passen auf fast alles: erst nach dem Zerlegen in bekannte Teile versuchen
        # Erst Vorlagen, bei denen alles Eingesetzte bekannt oder neutral ist, dann das Zerlegen, zuletzt Vorlagen mit
        # Werten aus der Datei; „1 verknüpfte Dateien“ wird so nicht zu „1 verknüpfte files“
        long, short = ([t for t in ts if t[1] in text] for ts in (self.templates, self.short))
        return self.fill(text, depth, long, strict=True) or self.listing(text, depth) or self.tail(text, depth) \
            or self.count(text, depth) or self.fill(text, depth, short, strict=True) \
            or self.fill(text, depth, long) or self.fill(text, depth, short)

    def tail(self, text: str, depth: int) -> str | None:
        """Bekanntes Stück am Ende („97 B (Verhältnis 1.1 : 1)“); davor Bekanntes, Zahlen oder ein Wert."""
        for longest, pat, strong, _n in self.tails:
            if longest not in text or not (m := pat.fullmatch(text)):
                continue
            head = self.lookup(m.group(1), depth + 1)
            if head is None and not (strong or _neutral(m.group(1))):
                continue
            end = self.lookup(m.group(2), depth + 1)
            if end is not None:
                return (_dates(m.group(1)) if head is None else head) + end
        return None

    def count(self, text: str, depth: int) -> str | None:
        """„3 Objekte“, „2× Notiz“."""
        m = _COUNT.fullmatch(text)
        hit = self.lookup(m.group(2), depth + 1) if m else None
        if hit is None:
            return None
        name = hit.split(" ", 1)[0] == m.group(2).split(" ", 1)[0]  # gleich geschrieben, also ein Name („Windows“)
        return f"{m.group(1)} {hit if name else lower_terms(hit)}"

    def fill(self, text: str, depth: int, templates: list, strict: bool = False) -> str | None:
        for _n, _longest, pat, nums, quoted, en in templates:
            m = pat.fullmatch(text)
            if m:
                if text.count("(") == text.count(")") and any(g.count("(") != g.count(")") for g in m.groups()):
                    continue  # „A (B); auch: C (D)“ ist nicht „A ({0})“
                if strict and not all(n in quoted or not g or _neutral(g) or self.lookup(g, depth + 1) is not None
                                      for n, g in zip(nums, m.groups())):
                    continue
                got = {n: g if n in quoted else self.piece(g, depth + 1) for n, g in zip(nums, m.groups())}
                raw = dict(zip(nums, m.groups()))
                return _FILL.sub(lambda h: lower_terms(got[h.group(1)]) if h.group(2) and got[h.group(1)] != raw[h.group(1)]
                                 else got[h.group(1)], en)
        return None

    def piece(self, text: str, depth: int) -> str:
        hit = self.lookup(text, depth) if text else None
        return _dates(text) if hit is None else hit

    def listing(self, text: str, depth: int) -> str | None:
        """Zusammengesetztes („A, B und C“, „A (B)“): nur übersetzen, wenn jedes Stück bekannt oder neutral ist
        (Zahlen, Endungen wie „.zip“)."""
        for sep, new in (("; ", "; "), (": ", ": "), (" · ", " · "), (" – ", " – "), (" › ", " › "), ("+", "+"), (" und ", " and "), (", ", ", ")):
            if sep not in text:
                continue
            parts = _split(text, sep)
            if len(parts) == 1:
                continue
            out = self.pieces(parts, depth) or self.pieces([parts[0], sep.join(parts[1:])], depth) \
                or self.pieces([sep.join(parts[:-1]), parts[-1]], depth)
            if out:
                return new.join(out)
        cut = _last_bracket(text)
        out = self.pieces((text[:cut], text[cut + 2:-1]), depth) if cut > 0 else None
        return f"{out[0]} ({out[1]})" if out else None

    def pieces(self, parts, depth: int) -> list[str] | None:
        out, known = [], False
        for p in parts:
            hit = self.lookup(p, depth + 1) if p else p
            if hit is None and not _neutral(p):
                return None
            known |= hit is not None and p != ""
            out.append(_dates(p) if hit is None else hit)
        return out if known else None


@functools.cache
def _catalog(lang: str) -> _Catalog:
    return _Catalog(json.loads((resources.files(__name__) / f"{lang}.json").read_text(encoding="utf-8")))


_DATE = re.compile(r"(?<![\d.])(\d{2})\.(\d{2})\.(\d{4})(?= \d{2}:\d{2}|$)")


def _dates(text: str) -> str:
    """„06.05.2024 07:08:09“ → „2024-05-06 07:08:09“ (nur mit Uhrzeit oder am Textende)."""
    return _DATE.sub(r"\3-\2-\1", text)


@functools.lru_cache(maxsize=50_000)
def _translate(lang: str, text: str) -> str:
    hit = _catalog(lang).lookup(text)
    return _dates(text) if hit is None else hit


def tr(text: Any) -> Any:
    """Programmtext in die gewählte Sprache; Unbekanntes und alles, was kein Text ist, bleibt unverändert."""
    if _lang == "de" or not isinstance(text, str) or not text:
        return text
    return _translate(_lang, text)


def tr_name(name: str) -> str:
    """Feldname; davor darf ein Name aus der Datei stehen („Zuhause: Adresse“ → „Zuhause: Address“)."""
    out = tr(name)
    if out == name and _lang != "de" and isinstance(name, str):
        for sep in (": ", " – "):
            head, found, last = name.rpartition(sep)
            if found and (hit := tr(last)) != last:
                return f"{head}{sep}{hit}"
    return out


# ---------------------------------------------------------------------------------------------------------------
# Berichte (Dicts für Oberfläche und Export). Ändert die übergebenen Dicts.


def tr_value(group: str, cat: str, value: Any) -> Any:
    """Feldwert: nur übersetzen, was remmeta selbst formuliert hat."""
    if _lang == "de" or group.startswith(ENGINES) or cat in _FREE_CATS:
        return value
    one = _tr_line if group in _LINES or group.endswith("-Inhalt") else tr
    if isinstance(value, list):
        return [one(v) for v in value]
    return one(value)


# Gruppen, deren Werte remmeta aus vielen kurzen Angaben zusammensetzt („5 B, gespeichert, Zeit …, Unix-UID 501“):
# dort jede Angabe für sich übersetzen, auch wenn eine unbekannt ist (Dateiname, Kennung)
_LINES = {"Struktur", "E-Mail: Aufbau", "PDF-Fassungen", "Geodaten: Strecken"}


def _tr_line(value: Any) -> Any:
    whole = tr(value)
    if not isinstance(value, str) or ", " not in value or "\n" in value:
        return whole
    parts = ", ".join(" – ".join(tr(x) for x in part.split(" – ")) for part in _split(value, ", "))
    before = set(re.findall(_LETTER + "{3,}", value))  # die Fassung nehmen, in der weniger stehen blieb
    left = [sum(w in before for w in re.findall(_LETTER + "{3,}", x)) for x in (whole, parts)]
    return whole if left[0] <= left[1] else parts


def tr_field(group: str, f: Any) -> tuple[str, Any, str]:
    """(Name, Wert, Erklärung) eines ``inspect.model.Field`` für die Anzeige."""
    name = f.name if group.startswith(ENGINES) else tr_name(f.name)
    return name, tr_value(group, f.cat, f.value), tr(f.note)


def tr_fact(label: str, value: str) -> tuple[str, str]:
    return tr(label), value if label in _FREE_FACTS else tr(value)


def _keys(d: dict, *names: str) -> None:
    for n in names:
        v = d.get(n)
        if isinstance(v, list):
            d[n] = [tr(x) for x in v]
        elif v:
            d[n] = tr(v)


def tr_report(node: dict[str, Any]) -> dict[str, Any]:
    """Bericht aus ``ui.api.report_payload`` (mit allen eingebetteten Dateien). Die Schlüssel von ``groups`` bleiben."""
    if _lang == "de":
        return node
    _keys(node, "label", "origin", "warnings", "errors", "skipped_children")
    for group, fields in node.get("groups", {}).items():
        for f in fields:
            if not group.startswith(ENGINES):
                f["name"] = tr_name(f["name"])
            f["value"] = tr_value(group, f.get("cat", ""), f["value"])
            _keys(f, "note")
    s = node.get("summary") or {}
    _keys(s, "verdict", "headline", "marks")
    for fact in s.get("facts", []):
        fact["label"], fact["value"] = tr_fact(fact["label"], fact["value"])
        _keys(fact, "note")
    for x in s.get("findings", []):
        _keys(x, "text")
    for x in s.get("pairs", []):
        _keys(x, "label", "text")
    for sec in node.get("sections", []):
        _keys(sec, "title")
        for p in sec["parts"]:
            _keys(p, "label")
    for c in node.get("children", []):
        tr_report(c)
    return node


def tr_clean(d: dict[str, Any]) -> dict[str, Any]:
    """Bericht aus ``core.report.CleanReport.to_dict``; ``before``/``after`` sind Werte aus der Datei."""
    _keys(d, "kind_label", "status_text", "removed", "warnings", "error")
    return d


def tr_plan(d: dict[str, Any]) -> dict[str, Any]:
    """Feldliste und Ergebnis aus ``ui.api._plan_payload``."""
    if _lang == "de":
        return d
    _keys(d, "error", "hints", "create")
    d["preset_labels"] = {k: tr(v) for k, v in d.get("preset_labels", {}).items()}
    for side in ("source", "target"):
        _keys(d.get(side) or {}, "label", "error")
    for r in d.get("rows", []):
        tr_row(r)
    _keys(d.get("result") or {}, "message", "errors", "notes")
    return d


def tr_batch(d: dict[str, Any]) -> dict[str, Any]:
    """Vorschau und Ergebnis vieler Dateien aus ``transfer.edit.overview`` bzw. ``transfer.batch.result_dict``."""
    if _lang == "de":
        return d
    d["errors"] = {k: tr(v) for k, v in d.get("errors", {}).items()}
    for r in d["rows"]:
        _keys(r, "label", "error", "hints", "message", "problems", "notes")
        for k in ("date_now", "file_time", "file_now"):
            if r.get(k):
                r[k] = _dates(r[k]).replace("(Zone angenommen)", tr("(Zone angenommen)"))
        for cell in ("date", "place", "description"):
            if r.get(cell):
                _keys(r[cell], "reason", "result")
                for k in ("before", "after"):
                    if isinstance(r[cell].get(k), str):
                        r[cell][k] = _dates(r[cell][k]).replace("(Zone angenommen)", tr("(Zone angenommen)"))
    return d


def tr_row(r: dict[str, Any]) -> dict[str, Any]:
    if _lang == "de":
        return r
    _keys(r, "label", "reason", "result", "note", "fs_suggest")
    for k in ("source_text", "target_text", "target_before"):  # Werte aus der Datei: nur das Datumsformat
        if isinstance(r.get(k), str):
            r[k] = _dates(r[k]).replace("(Zone angenommen)", tr("(Zone angenommen)"))
    for a in r.get("actions", []):
        _keys(a, "reason")
    return r
