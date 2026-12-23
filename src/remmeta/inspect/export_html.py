"""Bericht als eigenständige HTML-Datei (ohne Skripte, ohne nachgeladene Dateien, öffnet in jedem Browser).

Wie in der App ohne Hervorhebung heikler Werte; das Urteil sagt in Worten, was die Datei verrät."""

from __future__ import annotations

import datetime as dt
from html import escape

from .. import __version__
from ..i18n import language, tr, tr_fact, tr_field
from . import fmt
from .model import Report
from .sections import section_fields, sections
from .summary import Summary, summarize

_CSS = """
:root{--paper:#edf0f3;--surface:#fbfcfd;--sunken:#e4e8ed;--ink:#1a2438;--muted:#5b6577;--rule:#d5dbe3;
--ok:#2e7a57}
@media (prefers-color-scheme:dark){:root{--paper:#12161d;--surface:#1a2029;--ink:#e4e8ee;--muted:#98a2b3;
--sunken:#151a22;--rule:#2a3240;--ok:#5cc28f}}
*{box-sizing:border-box}
body{margin:0;background:var(--paper);color:var(--ink);font:14px/1.5 "Segoe UI Variable Text","Segoe UI",
system-ui,-apple-system,sans-serif}
main{max-width:980px;margin:0 auto;padding:32px 24px 64px}
h1{font:600 20px/1.3 inherit;margin:0;overflow-wrap:anywhere}
.meta{color:var(--muted);margin:2px 0 20px;overflow-wrap:anywhere}
.preview{float:right;max-width:180px;max-height:180px;margin:0 0 12px 18px;border-radius:5px;border:1px solid var(--rule)}
.pair{margin:14px 0 0;clear:both}.pair img{max-height:160px;max-width:240px;margin-right:12px;border-radius:5px;border:1px solid var(--rule)}
.befund{background:var(--surface);border:1px solid var(--rule);border-radius:10px;padding:20px 24px;margin-bottom:24px}
.verdict{font:400 24px/1.3 ui-serif,"Sitka Heading",Georgia,serif;margin:0 0 16px}
.verdict.ok::before{content:"✓ ";color:var(--ok)}
.verdict.unsure::before{content:"? ";color:var(--muted)}
dl{display:grid;grid-template-columns:max-content 1fr;gap:10px 24px;margin:0}
dt{color:var(--muted)}dd{margin:0;overflow-wrap:anywhere}
ul.findings{margin:16px 0 0;padding-left:20px}ul.findings li{margin:6px 0}
section.group{background:var(--surface);border:1px solid var(--rule);border-radius:10px;margin:0 0 16px;overflow:hidden}
section.group h3{margin:0;padding:11px 16px 9px;font-size:14.5px;background:var(--sunken);border-bottom:1px solid var(--rule)}
section.group h3 small{color:var(--muted);font-weight:400}
table{width:100%;border-collapse:collapse;font-size:13px}
td{padding:9px 16px;border-top:1px solid var(--rule);vertical-align:top}tr:first-child td{border-top:0}
tr.src th{text-align:left;font-size:12px;font-weight:600;color:var(--muted);padding:14px 16px 4px;
border-top:1px solid var(--rule)}tr.src:first-child th{border-top:0;padding-top:10px}tr.src+tr td{border-top:0}
td.n{width:32%;color:var(--muted);overflow-wrap:anywhere}
td.v{font-family:"Cascadia Mono",ui-monospace,Consolas,monospace;font-size:12.5px;white-space:pre-wrap;
overflow-wrap:anywhere}
td.v small{display:block;margin-top:3px;font-family:"Segoe UI",system-ui,sans-serif;color:var(--muted)}
.child{margin:20px 0 0 18px;padding-left:16px;border-left:3px solid var(--rule)}
.child h2{font:600 16px/1.3 inherit;margin:0;overflow-wrap:anywhere}
table.cols th{text-align:left;font-size:12px;font-weight:600;color:var(--muted);padding:10px 12px;background:var(--sunken)}
table.cols td{padding:9px 12px;overflow-wrap:break-word;border-top:1px solid var(--rule)}
table.cols td:first-child{overflow-wrap:anywhere}.ergebnis{margin-top:16px}
footer{color:var(--muted);font-size:12px;margin-top:40px}
"""


def _value(v) -> str:
    return ", ".join(map(str, v)) if isinstance(v, list) else str(v)


def _verdict_html(s: Summary) -> str:
    return f'<p class="verdict {s.level}">{escape(tr(s.verdict))}</p>'


def _img(src: str, alt: str, cls: str) -> str:
    if not src.startswith("data:image/jpeg;base64,"):
        return ""
    return f'<img class="{cls}" src="{escape(src)}" alt="{escape(alt)}">'


def _summary_html(s: Summary, preview: str = "") -> str:
    rows = []
    for f in s.facts:
        label, value = tr_fact(f.label, f.value)
        val = escape(value)
        if f.link:
            val += f'<br><small>{escape(f.link)}</small>'
        rows.append(f"<dt>{escape(label)}</dt><dd>{val}</dd>")
    out = [_img(preview, tr("Vorschau"), "preview"), _verdict_html(s)]
    if rows:
        out.append("<dl>" + "".join(rows) + "</dl>")
    for pair in s.pairs:
        out.append('<figure class="pair">' + _img(pair["main"], tr("Bild"), "pair") + _img(pair["other"], tr(pair["label"]), "pair")
                   + f"<figcaption>{escape(tr(pair['label']))} {escape(tr(pair['text']))}</figcaption></figure>")
    if s.findings:
        out.append('<ul class="findings">' + "".join(
            f"<li>{escape(tr(f.text))}" + (f" <small>({escape(f.where)})</small>" if f.where else "") + "</li>"
            for f in s.findings) + "</ul>")
    return '<section class="befund">' + "".join(out) + "</section>"


def _row(group: str, f) -> str:
    name, value, note = tr_field(group, f)
    val = escape(_value(value))
    if note:
        val += f"<small>{escape(note)}</small>"
    title = f' title="{escape(f.key)}"' if f.key else ""
    return f'<tr><td class="n"{title}>{escape(name)}</td><td class="v">{val}</td></tr>'


def _groups_html(r: Report) -> str:
    """Felder nach Bedeutung (wie in der App); die Quelle steht als Zwischenzeile im Abschnitt."""
    out = []
    for sec in sections(r):
        parts = section_fields(r, sec)
        labels = not (len(parts) == 1 and parts[0][0].label == sec.title)
        rows = []
        for part, fields in parts:
            if labels:
                rows.append(f'<tr class="src"><th colspan="2">{escape(tr(part.label))}</th></tr>')
            rows += [_row(part.group, f) for f in fields]
        out.append(f'<section class="group"><h3>{escape(tr(sec.title))}</h3><table>{"".join(rows)}</table></section>')
    return "".join(out)


def _node_html(r: Report) -> str:
    where = escape(tr(r.origin)) + (f" {tr('bei')} 0x{r.offset:X}" if r.offset is not None else "")
    s = summarize(r)
    parts = [f'<div class="child"><h2>{escape(r.name)}</h2>',
             f'<p class="meta">{escape(tr(r.label))}, {escape(fmt.size(r.size, exact=False))}; {where}</p>',
             _verdict_html(s), _groups_html(r)]
    parts += [_node_html(c) for c in r.children]
    parts.append("</div>")
    return "".join(parts)


def page(title: str, body: list[str]) -> str:
    """Rahmen aller HTML-Berichte. ``body``: fertiges HTML, Werte darin schon mit ``escape`` geschützt."""
    now = dt.datetime.now().astimezone().isoformat(sep=" ", timespec="seconds")
    foot = "<footer>" + escape(tr(f"Erstellt mit remmeta {__version__} am {fmt.date(now)}.")) + "</footer>"
    return (f"<!DOCTYPE html><html lang=\"{language()}\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'; img-src data:\">"
            f"<title>{escape(title)} – remmeta</title><style>{_CSS}</style></head>"
            f"<body><main>{''.join(body)}{foot}</main></body></html>")


def render_html(report: Report) -> str:
    s = summarize(report)
    body = [f"<h1>{escape(report.name)}</h1>",
            f'<p class="meta">{escape(report.path or "")}</p>',
            _summary_html(s, report.preview), _groups_html(report)]
    if report.skipped_children:
        body.append('<p class="meta">' + escape(tr("Nicht untersucht:") + " " + "; ".join(map(tr, report.skipped_children))) + "</p>")
    body += [_node_html(c) for c in report.children]
    return page(report.name, body)
