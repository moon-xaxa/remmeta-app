"""Berichte zum Speichern: „Bereinigen“ als HTML, Ergebnistabellen von „Übertragen“ als HTML, JSON und Text.

Den Bericht einer Datei („Anzeigen“) erzeugen ``inspect/export_html.py``, ``inspect/render.py`` und ``ui/api.py``;
„Bereinigen“ als JSON und Text steht in ``core/report.py``."""

from __future__ import annotations

import datetime as dt
import json
from html import escape
from pathlib import Path
from typing import Any

from .. import __version__
from ..core.report import CleanReport, totals
from ..i18n import tr, tr_clean
from ..inspect.export_html import page


def _row(name: str, value: str) -> str:
    return f'<tr><td class="n">{escape(name)}</td><td class="v">{escape(value)}</td></tr>'


def _head(text: str) -> str:
    return f'<tr class="src"><th colspan="2">{escape(text)}</th></tr>'


def clean_html(reports: list[CleanReport]) -> str:
    """Bericht über bereinigte Dateien. Enthält wie die Textfassung die entfernten Werte."""
    title = tr("bereinigt").capitalize()
    body = [f"<h1>{escape(title)}</h1>", f'<p class="meta">{escape(totals(reports))}</p>']
    for r in reports:
        d = tr_clean(r.to_dict())
        rows = [_row(tr("Datei"), r.source)]
        if r.output:
            rows.append(_row(tr("Kopie:").rstrip(":"), r.output))
        if d["error"]:
            rows.append(_row(tr("Fehler:").rstrip(":"), d["error"]))
        rows += [_row(tr("Hinweis:").rstrip(":"), w) for w in d["warnings"]]
        if d["removed"]:
            rows.append(_head(tr("Entfernte Teile:").rstrip(":")))
            rows += [f'<tr><td colspan="2">{escape(x)}</td></tr>' for x in d["removed"]]
        if d["removed_entries"]:
            rows.append(_head(tr("Entfernte Einträge:").rstrip(":")))
            rows += [_row(k, r.before[k]) for k in d["removed_entries"]]
        if r.after:
            rows.append(_head(tr("Übrig:").rstrip(":")))
            rows += [_row(k, v) for k, v in r.after.items()]
        body.append(f'<section class="group"><h3>{escape(Path(r.source).name)} <small>{escape(d["status_text"])}</small></h3>'
                    f'<table>{"".join(rows)}</table></section>')
    body.append(f'<p class="meta">{escape(tr("Entfernt Metadaten, nicht den Inhalt (Text, Gesichter, Stimmen)."))}</p>')
    return page(title, body)


# --- Ergebnistabelle von „Übertragen“ -------------------------------------------------------------------------
# Die Oberfläche übergibt, was sie zeigt (schon übersetzt): {"title", "info": [[schlüssel, name, wert], …],
# "columns": [[schlüssel, name], …], "rows": [[wert, …], …]}


def table_html(table: dict[str, Any]) -> str:
    info = "".join(f"<dt>{escape(str(n))}</dt><dd>{escape(str(v))}</dd>" for _k, n, v in table["info"])
    head = "".join(f"<th>{escape(str(n))}</th>" for _k, n in table["columns"])
    rows = "".join("<tr>" + "".join(f"<td>{escape(str(v))}</td>" for v in row) + "</tr>" for row in table["rows"])
    return page(str(table["title"]), [
        f"<h1>{escape(str(table['title']))}</h1>", f'<section class="befund ergebnis"><dl>{info}</dl></section>',
        f'<section class="group"><table class="cols"><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table></section>'])


def table_json(table: dict[str, Any]) -> str:
    keys = [k for k, _n in table["columns"]]
    info: dict[str, Any] = {}
    for k, _n, v in table["info"]:  # mehrere Hinweise o. Ä. als Liste
        info[k] = v if k not in info else [*(info[k] if isinstance(info[k], list) else [info[k]]), v]
    data = {"remmeta": __version__, "erstellt": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            **info, "zeilen": [dict(zip(keys, row)) for row in table["rows"]]}
    return json.dumps(data, ensure_ascii=False, indent=2)


def table_text(table: dict[str, Any]) -> str:
    """Je Zeile ein Absatz: Pfade und Werte sind oft zu lang für Spalten."""
    lines = [f"remmeta – {table['title']} ({dt.datetime.now().astimezone():%d.%m.%Y %H:%M})", ""]
    lines += [f"{n}: {v}" for _k, n, v in table["info"]]
    for row in table["rows"]:
        lines += ["", str(row[0])]
        lines += [f"  {n}: {v}" for (_k, n), v in zip(table["columns"][1:], row[1:])]
    return "\n".join(lines) + "\n"
