"""Kommandozeile: ``remmeta`` (App-Fenster) und die Befehle ``inspect``, ``clean``, ``transfer``, ``edit``, ``takeout``,
``menu``, ``tools`` und ``app``."""

from __future__ import annotations

import argparse
import os
import sys
import warnings

from . import __version__
from .i18n import tr, tr_plan, tr_report


def _cmd_tools(_: argparse.Namespace) -> int:
    from .core import tools

    print(tr(f"remmeta {__version__} - Plattform {tools.platform_tag()}"))
    ok = True
    vers = tools.versions()
    for name in (*tools.TOOL_NAMES, "mediainfo"):
        if name == "mediainfo":
            where = "pymediainfo"
        else:
            try:
                cmd = tools.find(name)
                where = f"{cmd.source}: {cmd.path}"
            except tools.ToolNotFoundError:
                where = tr("nicht gefunden")
        version = vers.get(name)
        ok &= version is not None
        print(f"  {name:10} {version or tr('FEHLT'):36} {where}")
    if not ok and not tools.is_built():  # im gebauten Programm gibt es das Skript nicht
        print("\n" + tr("Fehlende Programme: `python scripts/fetch_tools.py` ausführen."), file=sys.stderr)
    return 0 if ok else 1


def _save_failed(e: OSError) -> int:
    """Bericht nicht speicherbar (Ordner fehlt, schreibgeschützt …): Meldung statt Absturz."""
    print(f"{tr('Speichern fehlgeschlagen:')} {e}", file=sys.stderr)
    return 2


def _blocked(e: Exception) -> bool:
    return getattr(e, "winerror", None) == 4551


def _run(args: argparse.Namespace) -> int:
    """Befehl ausführen; fehlt oder klemmt ExifTool (Smart App Control), gibt es eine Meldung statt eines Absturzes."""
    from .core.exiftool import ExifToolError
    from .core.tools import ToolNotFoundError

    try:
        return args.func(args)
    except (OSError, ToolNotFoundError, ExifToolError) as e:
        text = tr("ExifTool: Windows (Smart App Control) blockiert ein benötigtes Programm oder eine Bibliothek; "
                  "die Datei selbst ist in Ordnung") if _blocked(e) else tr(str(e))
        print(f"{tr('Fehler:')} {text}", file=sys.stderr)
        return 2


def _iter_files(paths: list[str]):
    from pathlib import Path

    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            yield from sorted(x for x in p.rglob("*") if x.is_file())
        else:
            yield p


def _backup(args: argparse.Namespace) -> bool:
    """Vor dem Schreiben sichern? Ohne Angabe gilt die gespeicherte Einstellung."""
    from .core.settings import load

    return load()["backup"] == "on" if args.sicherung is None else args.sicherung


def _targets(args: argparse.Namespace, paths: list[str]) -> list:
    """Dateien zum Ändern, ohne Sicherungen aus einem früheren Lauf."""
    from pathlib import Path

    from .core.backup import without_backups

    files, left_out = without_backups(_iter_files(paths), map(Path, paths))
    if left_out and not args.json:
        print(tr(f"Frühere Sicherungen ausgelassen: {left_out}"))
    return files


def _size(paths) -> str:
    from .inspect.fmt import size

    return size(sum(p.stat().st_size for p in paths if p.is_file()), exact=False)


def _cmd_inspect(args: argparse.Namespace) -> int:
    import json

    from .inspect import Limits, Options, inspect_path
    from .inspect.render import render_text
    from .inspect.universal.entropy import hexdump

    opts = Options(limits=Limits(max_depth=args.tiefe), engines=not args.ohne_engines)
    reports = []
    rc = 0
    for path in _iter_files(args.pfade):
        try:
            rep = inspect_path(path, opts)
        except (OSError, ValueError) as e:
            print(tr("Fehler bei") + f" {path}: {tr(str(e))}", file=sys.stderr)
            rc = 1
            continue
        reports.append(rep)
        if not args.json:
            print(render_text(rep, full=args.voll, children_full=args.alle))
            if args.hex:
                with open(path, "rb") as fh:
                    print(tr("[Hex-Ansicht, Anfang]"))
                    print(hexdump(fh.read(args.hex)))
            print()
    if args.html:
        from .ui.api import write_export

        try:
            if len(reports) == 1:
                write_export(reports[0], args.html, "html")
            elif reports:
                from pathlib import Path

                out = Path(args.html)
                out.mkdir(parents=True, exist_ok=True)
                for i, rep in enumerate(reports, 1):
                    write_export(rep, out / f"{i:03d}_{Path(rep.name).stem}.remmeta.html", "html")
        except OSError as e:
            rc = _save_failed(e)
    if args.json:
        from .ui.api import _strip_images

        data = [_strip_images(tr_report(r.to_dict())) for r in reports]
        text = json.dumps(data[0] if len(data) == 1 else data, ensure_ascii=False, indent=2, default=str)
        if args.out:
            try:
                with open(args.out, "w", encoding="utf-8") as fh:
                    fh.write(text)
            except OSError as e:
                rc = _save_failed(e)
        else:
            print(text)
    return rc


_STATUS = {"ok": "✓", "partial": "◐", "fail": "✗", "": " "}


def _run_batch(args: argparse.Namespace, batch, job, paths: list) -> int:
    """Viele Dateien nacheinander ändern (oder mit ``--probe`` nur zeigen)."""
    import json

    from .core.exiftool import ExifToolError
    from .i18n import tr_batch
    from .transfer import result_dict

    rows, worst, changing, saved = [], 0, [], []
    if job.backup and paths and not args.probe and not args.json:
        print(tr(f"Vor jeder Änderung wird eine Sicherung neben der Datei angelegt (zusammen höchstens {_size(paths)})."))
    counts = {"ok": 0, "partial": 0, "fail": 0, "none": 0}
    for p in paths:
        if args.probe:
            row = batch.preview(p, job)
        else:
            try:
                row = result_dict(*batch.run(p, job))
            except (OSError, ValueError, ExifToolError) as e:
                if _blocked(e):
                    raise  # träfe jede weitere Datei genauso: eine Meldung genügt
                row = {"path": str(p), "name": p.name, "error": str(e), "hints": [], "status": "fail", "problems": [str(e)]}
        row = tr_batch({"rows": [row]})["rows"][0]
        rows.append(row)
        if row.get("todo") or row.get("todo_fs"):
            changing.append(p)
        if row.get("backup"):
            saved.append(row["backup"])
        status = row.get("status") or ("fail" if row.get("error") else "")
        if status:
            counts[status] += 1
        worst = max(worst, {"fail": 2, "partial": 1}.get(status, 0))
        if args.json:
            continue
        parts = []
        for key, label in (("date", tr("Aufnahmedatum")), ("place", tr("Ort (GPS)")), ("description", tr("Beschreibung"))):
            c = row.get(key)
            if c and c.get("clears"):
                parts.append(f"{label}: {tr('wird gelöscht')}")
            elif c and c["after"] is not None:
                parts.append(f"{label}: {c['before'] or '–'} → {c['after']}")
            elif c and c["reason"]:
                parts.append(f"{label}: {c['reason']}")
        print(f" {_STATUS.get(status, '–') if not args.probe else '·'} {row['name']}" + (f"   {'; '.join(parts)}" if parts else ""))
        for x in [*([row["error"]] if row.get("error") else []), *(row.get("problems") or [])]:
            print(f"     {tr('Fehler:')} {x}", file=sys.stderr)
        for x in [*row.get("hints", []), *(row.get("notes") or [])]:
            print(f"     {tr('Hinweis:')} {x}")
        if row.get("backup"):
            print(f"     {tr('Sicherung:')} {row['backup']}")
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2, default=str))
    elif args.probe:
        if job.backup and changing:
            print("\n" + tr(f"Vorher würden Sicherungen angelegt: {len(changing)} ({_size(changing)})"))
        print("\n" + tr("(nur Probe, nichts geschrieben)"))
    else:
        print("\n" + tr(f"{counts['ok']} von {len(rows)} Dateien geändert, {counts['none']} ohne Änderung, "
                        f"{counts['partial'] + counts['fail']} mit Problemen"))
    return 0 if args.probe else worst


def _cmd_edit(args: argparse.Namespace) -> int:
    from .transfer import Batch, job

    j, errors = job("aendern", {"date": args.datum, "zone": args.zone, "shift": args.verschieben, "place": args.ort,
                                "file_times": not args.ohne_dateidaten, "backup": _backup(args)})
    if j is None:
        for e in errors.values() or ["Bitte --verschieben, --datum oder --ort angeben."]:
            print(f"{tr('Fehler:')} {tr(e)}", file=sys.stderr)
        return 2
    return _run_batch(args, Batch(), j, _targets(args, args.pfade))


def _cmd_takeout(args: argparse.Namespace) -> int:
    from pathlib import Path

    from .transfer import Batch, job
    from .transfer.takeout import scan

    if not Path(args.ordner).is_dir():
        print(f"{tr('Fehler:')} {tr('Bitte den Ordner des Google-Fotos-Exports wählen (entpackt).')}", file=sys.stderr)
        return 2
    found = scan(args.ordner)
    j, _ = job("google", {"prefer": args.google_bevorzugen, "backup": _backup(args)})
    batch = Batch(sidecars={str(p.absolute()): s for p, s in found.pairs})
    rc = _run_batch(args, batch, j, [p for p, _ in found.pairs])
    if found.without and not args.json:
        print(tr("Ohne passende JSON-Datei, nicht geändert:") + " " + ", ".join(p.name for p in found.without[:20])
              + (" …" if len(found.without) > 20 else ""))
    return rc


def _cmd_transfer(args: argparse.Namespace) -> int:
    import json

    if len(args.ziel) > 1:
        from pathlib import Path

        from .transfer import Batch, Job

        if args.tags or args.alle or args.dateidaten != "quelle" or args.ohne_dateidaten:
            print(f"{tr('Fehler:')} {tr('Bei mehreren Zielen geht nur --preset (und --leere-loeschen).')}", file=sys.stderr)
            return 2
        if not Path(args.quelle).is_file():
            print(f"{tr('Fehler:')} {tr(f'Quelle nicht gefunden: {args.quelle}')}", file=sys.stderr)
            return 2
        return _run_batch(args, Batch(), Job("viele", Path(args.quelle), args.preset or "datum", args.leere_loeschen,
                                             backup=_backup(args)), _targets(args, args.ziel))
    args.ziel = args.ziel[0]
    from .transfer import apply_plan, build_plan

    tags = [t for t in (args.tags or "").split(",") if t.strip()]
    preset = None if (tags and args.preset is None) else (args.preset or "datum")
    plan = build_plan(args.quelle, args.ziel, preset=preset, tags=tags, fs_mode=args.dateidaten,
                      clear_empty=args.leere_loeschen)
    if args.ohne_dateidaten:
        for r in plan.rows:
            if r.fs_which:
                r.selected = False
    if plan.error:
        print(f"{tr('Fehler:')} {tr(plan.error)}", file=sys.stderr)
        return 2
    backup = _backup(args)
    need = _size([plan.target.path]) if backup and (plan.selected_actions() or plan.selected_fs()) else ""
    if need and not args.probe and not args.json:
        print(tr(f"Vorher wird eine Sicherung neben der Datei angelegt ({need})."))
    result = None if args.probe else apply_plan(plan, backup=backup)
    if args.json:
        data = {"quelle": str(plan.source.path), "ziel": str(plan.target.path), "auswahl": plan.preset,
                "hinweise": [tr(h) for h in plan.hints], "felder": tr_plan({"rows": [r.to_dict() for r in plan.rows]})["rows"]}
        if result:
            data |= {"ergebnis": tr(result.message), "fehler": [tr(e) for e in result.errors], "warnungen": result.warnings,
                     "anmerkungen": [tr(n) for n in result.notes]}
            if result.backup:
                data["sicherung"] = str(result.backup)
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
        return result.exit_code if result else 0

    print(f"{tr('Quelle:')} {plan.source.path}  ({tr(plan.source.kind.label)})")
    print(f"{tr('Ziel:')}   {plan.target.path}  ({tr(plan.target.kind.label)}, {tr('wird direkt verändert')})")
    for h in plan.hints:
        print(f"{tr('Hinweis:')} {tr(h)}")
    print()
    head = tr("Ergebnis") if result else tr("Ziel danach")
    print(f"   {tr('Feld'):30} {tr('Quelle'):34} {tr('Ziel vorher'):28} {head}")
    for r in plan.rows:
        if not r.selected and not args.alle:
            continue
        mark = _STATUS.get(r.status, " ") if result else ("■" if r.selected else ("·" if r.usable else "-"))
        if result:
            after = tr(r.result or "")
            if r.status == "ok":
                after = r.target_text or tr("übernommen")
        else:
            after = (r.source_text if r.selected else tr(r.reason)) or ""
        before = r.target_before
        print(f" {mark} {tr(r.label)[:30]:30} {r.source_text[:34]:34} {before[:28]:28} {after}")
        if r.fs_suggest and not result:
            print(f"     ↳ {tr(r.fs_suggest)} (--dateidaten aufnahme)")
    if result:
        print()
        print(tr(result.message))
        for e in result.errors:
            print(f"{tr('Fehler:')} {tr(e)}", file=sys.stderr)
        for w in result.warnings:
            print(f"{tr('Warnung:')} {w}")
        for n in result.notes:
            print(f"{tr('Hinweis:')} {tr(n)}")
        if result.backup:
            print(f"{tr('Sicherung:')} {result.backup}")
        return result.exit_code
    if need:
        print("\n" + tr(f"Vorher würde eine Sicherung neben der Datei angelegt ({need})."))
    print("\n" + tr("(nur Probe, nichts geschrieben)"))
    return 0


def _cmd_clean(args: argparse.Namespace) -> int:
    from pathlib import Path

    from .core.pipeline import CleanOptions, clean_paths, collect, exit_code, folder_names
    from .core.report import to_json, totals

    from .handlers import Options

    opts = CleanOptions(out_dir=Path(args.out) if args.out else None, rename=args.rename, fixed_time=args.fixed_time,
                        handler=Options(paranoid=args.paranoid))

    def show(rep) -> None:
        if args.json:
            return
        print(rep.summary_line())
        for w in rep.warnings:
            print(f"  {tr('Hinweis:')} {tr(w)}")
        if args.voll:
            print("\n".join(rep.detail_lines()))

    reports = clean_paths(args.pfade, opts, progress=show)
    if args.json:
        print(to_json(reports))
    rc = exit_code(reports)
    if args.report:
        try:
            Path(args.report).write_text(to_json(reports), encoding="utf-8")
        except OSError as e:
            rc = _save_failed(e)
    if not args.json:
        ok = sum(r.ok for r in reports)
        print("\n" + totals(reports))
        if not args.rename and ok:
            print(tr("Hinweis: Die Dateinamen bleiben erhalten und können etwas verraten (--rename benennt neutral um)."))
        if args.rename and args.out and (names := folder_names(rel for _, rel in collect(args.pfade))):
            shown = ", ".join(names[:5]) + (" …" if len(names) > 5 else "")
            print(tr("Hinweis: Ordnernamen bleiben erhalten und können etwas verraten:") + f" {shown}")
        print(tr("Entfernt Metadaten, nicht den Inhalt (Text, Gesichter, Stimmen)."))
    return rc


def _cmd_menu(args: argparse.Namespace) -> int:
    from .core import shellmenu

    if not shellmenu.supported():
        print(tr("Das Rechtsklick-Menü gibt es bisher nur unter Windows."), file=sys.stderr)
        return 1
    if args.aktion == "on":
        shellmenu.enable()
    elif args.aktion == "off":
        shellmenu.disable()
    print(tr("Rechtsklick-Menü: eingeschaltet") if shellmenu.enabled() else tr("Rechtsklick-Menü: ausgeschaltet"))
    return 0


def _cmd_app(args: argparse.Namespace) -> int:
    if args.sammeln:  # aus dem Rechtsklick-Menü: je markierter Datei ein Aufruf, aber nur ein Fenster
        from .core.shellmenu import gather

        args.pfade = gather(args.pfade, args.bereich or "anzeigen")
        if args.pfade is None:
            return 0
    try:
        from .ui.window import run
    except ImportError as e:
        print(tr("Das App-Fenster braucht pywebview:") + f" {e}", file=sys.stderr)
        return 1
    if sys.platform == "linux" and os.environ.get("PYWEBVIEW_GUI") == "qt":  # fertiges Programm: Qt liegt bei
        try:
            import PySide6.QtWebEngineWidgets  # noqa: F401
        except ImportError as e:  # sehr schlankes System; sonst bricht pywebview mit einer irreführenden Meldung ab
            print(tr("Das Fenster startet nicht, weil dem System eine Bibliothek fehlt:") + f" {e}", file=sys.stderr)
            return 1
    selftest = ("uebertragen" if args.selbsttest_uebertragen else "bereinigen" if args.selbsttest_bereinigen
                else "1" if args.selbsttest else None)
    return run(args.pfade, debug=args.debug, selftest=selftest, area=args.bereich)


def main(argv: list[str] | None = None) -> int:
    # Pillow warnt roh auf der Konsole (z. B. „malformed MPO file“ bei Handy-JPEGs); der Bericht sagt das Nötige
    warnings.filterwarnings("ignore", category=UserWarning, module=r"PIL\.")
    # Umlaute und Sonderzeichen nie mit einem Absturz quittieren (Windows-Konsole/Pipes)
    for stream in (sys.stdout, sys.stderr):
        try:
            if not stream.isatty():
                stream.reconfigure(encoding="utf-8")
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    from .core.settings import apply_language

    apply_language()
    ap = argparse.ArgumentParser(prog="remmeta", description=tr("Metadaten anzeigen und entfernen."))
    ap.add_argument("--version", action="version", version=f"remmeta {__version__}")
    sub = ap.add_subparsers(dest="command")
    sub.add_parser("tools", help=tr("externe Programme und ihre Versionen anzeigen")).set_defaults(func=_cmd_tools)
    ins = sub.add_parser("inspect", help=tr("alles anzeigen, was sich über Dateien herausfinden lässt (ändert nichts)"))
    ins.add_argument("pfade", nargs="+", help=tr("Dateien oder Ordner (Ordner werden rekursiv gelesen)"))
    ins.add_argument("--json", action="store_true", help=tr("Ausgabe als JSON"))
    ins.add_argument("--out", help=tr("JSON in diese Datei schreiben (mit --json)"))
    ins.add_argument("--voll", action="store_true", help=tr("lange Werte nicht kürzen, Erklärungen zeigen"))
    ins.add_argument("--alle", action="store_true", help=tr("bei eingebetteten Dateien alle Gruppen zeigen"))
    ins.add_argument("--tiefe", type=int, default=3, help=tr("Ebenen eingebetteter Dateien (Standard 3)"))
    ins.add_argument("--hex", type=int, nargs="?", const=256, default=0, metavar="BYTES",
                     help=tr("Hex-Ansicht des Dateianfangs (Standard 256 Bytes)"))
    ins.add_argument("--ohne-engines", action="store_true", help=tr("ohne ExifTool/MediaInfo/ffprobe/Siegfried"))
    ins.add_argument("--html", metavar="DATEI", help=tr("Bericht als HTML speichern (bei mehreren Dateien: Ordner)"))
    ins.set_defaults(func=_cmd_inspect)
    tp = sub.add_parser("transfer", help=tr("Metadaten und Dateidaten von einer Quelle in ein Ziel übertragen "
                                         "(das Ziel wird direkt verändert)"))
    tp.add_argument("quelle", help=tr("Original (wird nur gelesen)"))
    tp.add_argument("ziel", nargs="+", help=tr("Datei oder mehrere Dateien, die die Daten bekommen (werden direkt verändert)"))
    tp.add_argument("--preset", choices=("datum", "datum-ort", "ort", "alles"),
                    help=tr("Schnellauswahl (Standard: datum)"))
    tp.add_argument("--tags", help=tr("Gruppen oder Tags, durch Komma getrennt (z. B. ort,geraet oder Keys:Make); "
                                   "ohne --preset nur diese"))
    tp.add_argument("--dateidaten", choices=("quelle", "aufnahme"), default="quelle",
                    help=tr("Dateisystem-Zeiten aus der Quelle (Standard) oder = Aufnahmedatum"))
    tp.add_argument("--ohne-dateidaten", action="store_true", help=tr("Dateisystem-Zeiten nicht setzen"))
    tp.add_argument("--leere-loeschen", action="store_true",
                    help=tr("gewählte Gruppen, die in der Quelle leer sind, im Ziel löschen (z. B. einen alten Ort)"))
    tp.add_argument("--probe", action="store_true", help=tr("nur anzeigen, was übertragen würde"))
    tp.add_argument("--alle", action="store_true", help=tr("auch nicht gewählte Felder auflisten"))
    tp.add_argument("--json", action="store_true", help=tr("Ausgabe als JSON"))
    tp.set_defaults(func=_cmd_transfer)
    ed = sub.add_parser("edit", help=tr("Aufnahmedatum und Ort von Hand ändern (die Dateien werden direkt verändert)"))
    ed.add_argument("pfade", nargs="+", help=tr("Dateien oder Ordner (Ordner werden rekursiv gelesen)"))
    ed.add_argument("--verschieben", metavar="ZEIT", help=tr("Aufnahmedatum verschieben, z. B. +1:30 (Stunden:Minuten) oder --verschieben=\"-1d 2h\""))
    ed.add_argument("--datum", metavar="ZEIT", help=tr("Aufnahmedatum festlegen, z. B. \"2024-05-06 14:30\""))
    ed.add_argument("--zone", default="", help=tr("Zeitzone zu --datum, z. B. +02:00 (Standard: die dieses Rechners)"))
    ed.add_argument("--ort", metavar="ORT", help=tr("Ort festlegen: \"47.1371, 19.5754\" oder ein Karten-Link mit Koordinaten"))
    ed.add_argument("--ohne-dateidaten", action="store_true",
                    help=tr("„Erstellt“ und „Geändert“ der Datei nicht auf das Aufnahmedatum setzen"))
    ed.set_defaults(func=_cmd_edit)
    go = sub.add_parser("takeout", help=tr("Google-Fotos-Export: Datum, Ort und Beschreibung aus den JSON-Dateien in die "
                                           "Fotos eintragen (werden direkt verändert)"))
    go.add_argument("ordner", help=tr("entpackter Ordner des Exports"))
    go.add_argument("--google-bevorzugen", action="store_true",
                    help=tr("vorhandenes Datum und vorhandenen Ort ersetzen, wenn Google Fotos etwas anderes sagt"))
    go.set_defaults(func=_cmd_takeout)
    for x in (ed, go):
        x.add_argument("--probe", action="store_true", help=tr("nur anzeigen, was geändert würde"))
        x.add_argument("--json", action="store_true", help=tr("Ausgabe als JSON"))
    for x in (tp, ed, go):
        g = x.add_mutually_exclusive_group()
        g.add_argument("--sicherung", action="store_true", default=None,
                       help=tr("vorher eine Sicherung neben der Datei anlegen (Standard: wie in den Einstellungen des Fensters)"))
        g.add_argument("--keine-sicherung", dest="sicherung", action="store_false", default=None, help=tr("ohne Sicherung ändern"))
    cl = sub.add_parser("clean", help=tr("bereinigte Kopien erzeugen (die Originale bleiben unverändert)"))
    cl.add_argument("pfade", nargs="+", help=tr("Dateien oder Ordner (Ordner werden rekursiv gelesen)"))
    cl.add_argument("--out", metavar="ORDNER", help=tr("Zielordner (Standard: neben dem Original); Ordner werden gespiegelt"))
    cl.add_argument("--rename", action="store_true", help=tr("Dateinamen neutralisieren (datei_0001.jpg …)"))
    cl.add_argument("--fixed-time", action="store_true",
                    help=tr("Datei-Zeitstempel der Kopie auf 2000-01-01 statt auf jetzt setzen"))
    cl.add_argument("--paranoid", action="store_true",
                    help=tr("Bilder zusätzlich aus den Pixeln neu kodieren (entfernt auch Unbekanntes; JPEG, AVIF und "
                         "verlustbehaftetes WebP verlieren etwas Qualität; HEIC geht nicht)"))
    cl.add_argument("--report", metavar="DATEI.json", help=tr("Bericht als JSON speichern"))
    cl.add_argument("--json", action="store_true", help=tr("Bericht als JSON ausgeben"))
    cl.add_argument("--voll", action="store_true", help=tr("je Datei auflisten, was entfernt wurde und was übrig ist"))
    cl.set_defaults(func=_cmd_clean)
    me = sub.add_parser("menu", help=tr("Einträge im Rechtsklick-Menü des Explorers ein- oder ausschalten (Windows)"))
    me.add_argument("aktion", choices=("on", "off", "status"), nargs="?", default="status")
    me.set_defaults(func=_cmd_menu)
    app = sub.add_parser("app", help=tr("App-Fenster öffnen (Standard ohne Befehl)"))
    app.add_argument("pfade", nargs="*", help=tr("Dateien oder Ordner, die sofort untersucht werden"))
    app.add_argument("--bereich", choices=("anzeigen", "bereinigen", "uebertragen"),
                     help=tr("Bereich, in dem die Dateien geöffnet werden (Standard: anzeigen)"))
    app.add_argument("--sammeln", action="store_true", help=argparse.SUPPRESS)
    app.add_argument("--debug", action="store_true", help=tr("Entwicklerwerkzeuge im Fenster erlauben"))
    app.add_argument("--selbsttest", action="store_true", help=argparse.SUPPRESS)
    app.add_argument("--selbsttest-uebertragen", action="store_true", help=argparse.SUPPRESS)
    app.add_argument("--selbsttest-bereinigen", action="store_true", help=argparse.SUPPRESS)
    app.set_defaults(func=_cmd_app)
    args = ap.parse_args(argv)
    if not getattr(args, "func", None):
        return _cmd_app(ap.parse_args(["app"]))
    return args.func(args) if args.func is _cmd_app else _run(args)


if __name__ == "__main__":
    raise SystemExit(main())
