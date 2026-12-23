"""Bericht als Text für das Terminal."""

from __future__ import annotations

from ..i18n import tr, tr_fact, tr_field
from .model import RISK_INFO, RISK_WARN, Report
from .sections import section_fields, sections
from .universal.fsinfo import human_size

_MARK = {RISK_WARN: "!", RISK_INFO: "·", "": " "}


def _value(v, full: bool) -> str:
    s = ", ".join(map(str, v)) if isinstance(v, list) else str(v)
    s = s.replace("\r", "").replace("\n", " ⏎ ")
    if not full and len(s) > 160:
        s = s[:157] + "…"
    return s


def render_summary(report: Report) -> list[str]:
    from .summary import summarize

    s = summarize(report)
    mark = {"warn": "!", "info": "·", "ok": "✓", "unsure": "?"}
    out = [f"{mark[s.level]} {tr(s.verdict)}", f"  {tr(s.headline)}"]
    facts = [(f, *tr_fact(f.label, f.value)) for f in s.facts]
    width = min(26, max((len(label) for _f, label, _v in facts), default=0))
    for f, label, value in facts:
        out.append(f"  {_MARK.get(f.risk, ' ')} {label.ljust(width)}  {value}" + (f"  <{f.link}>" if f.link else ""))
    return out


def render_text(report: Report, *, full: bool = False, children_full: bool = False, summary: bool = True) -> str:
    lines: list[str] = []
    if summary:
        lines += [tr("Zusammenfassung"), *render_summary(report), ""]
    _render(report, lines, "", full, children_full)
    return "\n".join(lines)


def _render(r: Report, out: list[str], indent: str, full: bool, children_full: bool) -> None:
    top = r.depth == 0
    title = r.path if top and r.path else r.name
    out.append(f"{indent}{'═' * 3} {title} {'═' * 3}")
    where = ""
    if not top:
        where = f"  ·  {tr(r.origin)}" + (f" @ 0x{r.offset:X}" if r.offset is not None else "")
    out.append(f"{indent}{tr(r.label)}  ·  {human_size(r.size)}{where}")
    if r.warnings:
        out.append(indent + tr("Warnungen:"))
        out += [f"{indent}  ! {tr(w)}" for w in r.warnings]
    if r.errors:
        out.append(indent + tr("Fehler in Analysemodulen:"))
        out += [f"{indent}  x {tr(e)}" for e in r.errors]
    show_all = top or children_full
    for sec in sections(r):
        parts = section_fields(r, sec)
        if not show_all:
            # bei eingebetteten Dateien nur Auffälliges zeigen (vom Dateityp nur die erste Zeile)
            parts = [(p, fs[:1] if p.group == "Dateityp" else [f for f in fs if f.risk]) for p, fs in parts]
            parts = [(p, fs) for p, fs in parts if fs]
            if not parts:
                continue
        out.append(f"{indent}[{tr(sec.title)}]")
        labels = not (len(parts) == 1 and parts[0][0].label == sec.title)
        parts = [(p, [(f, *tr_field(p.group, f)) for f in fs]) for p, fs in parts]
        width = min(34, max((len(x[1]) for _p, fs in parts for x in fs), default=0))
        for part, fields in parts:
            if labels:
                out.append(f"{indent}  – {tr(part.label)}")
            for f, name, value, note in fields:
                note = f"   ({note})" if note and full else ""
                out.append(f"{indent}  {_MARK.get(f.risk, ' ')} {name.ljust(width)}  {_value(value, full)}{note}")
    if r.skipped_children:
        out.append(indent + tr("Nicht analysiert:") + " " + "; ".join(map(tr, r.skipped_children[:20])) +
                   (f" … (+{len(r.skipped_children) - 20})" if len(r.skipped_children) > 20 else ""))
    for i, c in enumerate(r.children, 1):
        out.append(f"{indent}── {tr('Eingebettet')} {i}/{len(r.children)} ──")
        _render(c, out, indent + "    ", full, children_full)
