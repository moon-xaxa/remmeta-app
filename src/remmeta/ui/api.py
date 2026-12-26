"""Python-Funktionen, die die Oberfläche über pywebview (``js_api``) aufruft.

Kein Server, kein offener Port: pywebview leitet die Aufrufe direkt weiter. Jede öffentliche Methode ist aus
JavaScript erreichbar; interne Attribute beginnen deshalb mit ``_``.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import os
import re
import threading
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .. import __version__, i18n
from ..core import progress, settings, shellmenu
from ..core.backup import without_backups
from ..core.reveal import reveal
from ..i18n import tr, tr_batch, tr_clean, tr_plan, tr_report, tr_row
from ..inspect import Options, Report, inspect_path
from ..inspect.sections import sections
from ..inspect.summary import summarize
from ..inspect.universal.entropy import hexdump
from ..transfer import Batch

MAX_FILES = 2000  # pro Hineinziehen/Ordner
HEX_MAX = 64 * 1024
PREVIEW_CLEAN = 240  # Vorher/Nachher-Bilder beim Bereinigen (Kantenlänge in Pixeln)
# pywebview lässt vor der Klammer nur Buchstaben, Ziffern und Leerzeichen zu (kein Bindestrich)
SAVE_TYPES = {"html": "HTML (*.html)", "json": "JSON (*.json)", "txt": "Text (*.txt)"}
PREVIEW_LARGE = 2400  # Großansicht mit Zoom (Kantenlänge in Pixeln)


def report_payload(report: Report) -> dict[str, Any]:
    """Bericht als Dict für Oberfläche und JSON-Export; jede Datei im Baum mit eigener Zusammenfassung."""

    def node(r: Report) -> dict[str, Any]:
        d = {k: v for k, v in r.to_dict().items() if k != "children"}
        d["summary"] = summarize(r).to_dict()
        d["sections"] = [sec.to_dict() for sec in sections(r)]  # Anzeige nach Bedeutung (verweist auf groups)
        d["children"] = [node(c) for c in r.children]
        return d

    return node(report)


def expand_paths(paths: list[str], limit: int = MAX_FILES, *, backups: bool = True) -> dict[str, Any]:
    """Ordner rekursiv auflösen. Gibt Dateien (sortiert, ohne Doppelte) und die Zahl ausgelassener zurück. ``backups=False``:
    ohne Sicherungen aus einem früheren Übertragen; ihre Zahl steht dann in ``backups``."""
    files: list[str] = []
    seen: set[str] = set()
    skipped = 0
    found: list[Path] = []
    for raw in paths:
        p = Path(raw)
        found += sorted(x for x in p.rglob("*") if x.is_file()) if p.is_dir() else [p] if p.is_file() else []
    left_out = 0
    if not backups:
        found, left_out = without_backups(found, map(Path, paths))
    for x in found:
        key = os.path.normcase(str(x.absolute()))
        if key in seen:
            continue
        if len(files) >= limit:
            skipped += 1
            continue
        seen.add(key)
        files.append(str(x.absolute()))
    return {"files": files, "skipped": skipped} | ({} if backups else {"backups": left_out})


def _large_preview(path: Path) -> str:
    """Bilder und RAW groß verkleinert; andere Typen (z. B. Video) haben keine große Vorschau."""
    from ..core.detect import detect
    from ..inspect.special.images import make_preview

    try:
        if detect(path).family not in ("image", "raw") or not 0 < path.stat().st_size <= 512 * 1024 * 1024:
            return ""
    except OSError:
        return ""
    return make_preview(path, PREVIEW_LARGE)


class Api:
    def __init__(self, options: Options | None = None):
        self._window = None  # wird von window.py gesetzt
        self._options = options or Options()
        self._reports: dict[str, Report] = {}
        self._lock = threading.Lock()  # ExifTool-Prozess nicht von mehreren Threads gleichzeitig nutzen
        self._settings_lock = threading.Lock()
        self._counter = 0
        self._selftest: dict | None = None  # nur beim Selbsttest (window.run(selftest=...))
        self._tplan_run = 0  # laufende Nummer der Anfragen: nur die neueste Feldliste gilt
        self._tplan = None  # Feldliste des Bereichs „Übertragen“ (transfer.plan.TransferPlan)
        self._tresult: dict[str, Any] | None = None  # Ergebnis des letzten Übertragens (deutsch, für Sprachwechsel)
        self._batch = Batch()  # „Übertragen“ mit vielen Dateien
        self._backups: set[str] = set()  # in dieser Sitzung angelegte Sicherungen
        self._creports: list = []  # Berichte des Bereichs „Bereinigen“ (core.report.CleanReport)

    # --- Einstellungen ---------------------------------------------------------------------------------------

    def settings_set(self, changes: dict[str, str]) -> dict[str, Any]:
        """Sprache und/oder Darstellung ändern: sofort anwenden und speichern. ``error``: gilt nur bis zum Beenden."""
        with self._settings_lock:  # pywebview ruft aus mehreren Threads auf: nacheinander lesen und schreiben
            return self._settings_set(changes if isinstance(changes, dict) else {})

    def _settings_set(self, changes: dict[str, str]) -> dict[str, Any]:
        try:
            out: dict[str, Any] = settings.save(changes)
        except OSError as e:
            out = settings.load() | {k: v for k, v in changes.items() if v in settings.CHOICES.get(k, ())}
            out["error"] = str(e.strerror or e)
        if "language" in changes:
            i18n.set_language(out["language"])
            if shellmenu.enabled():
                try:
                    shellmenu.enable()  # Beschriftung in der neuen Sprache
                except OSError:
                    pass
        if self._window is not None:
            from .window import apply_title_bar

            apply_title_bar(self._window, out["theme"])
        return out | {"lang": i18n.language()}

    def shell_menu(self, on: bool) -> dict[str, Any]:
        """Einträge im Rechtsklick-Menü des Explorers ein- oder ausschalten (nur Windows, nur auf Klick)."""
        with self._settings_lock:
            try:
                (shellmenu.enable if on else shellmenu.disable)()
            except OSError as e:
                return {"on": shellmenu.enabled(), "error": str(e.strerror or e)}
            return {"on": shellmenu.enabled()}

    def progress(self, area: str) -> float | None:
        """Wie weit der laufende Vorgang in der aktuellen Datei ist (0 bis 0,99); ``None``: nicht bekannt."""
        return progress.fraction(area)

    def clean_reveal(self, output: str) -> bool:
        """Eine in diesem Durchlauf angelegte Kopie im Dateimanager zeigen (kein beliebiger Pfad)."""
        return any(r.output == output for r in self._creports if r.output) and reveal(output)

    def transfer_reveal(self, backup: str) -> bool:
        """Eine in dieser Sitzung angelegte Sicherung im Dateimanager zeigen (kein beliebiger Pfad)."""
        return backup in self._backups and reveal(backup)

    def clean_translated(self, paths: list[str]) -> dict[str, Any]:
        """Nach einem Sprachwechsel: Berichte und Typbezeichnungen des Bereichs „Bereinigen“ in der neuen Sprache."""
        from ..core.detect import detect

        labels = {}
        for p in paths or []:
            try:
                labels[p] = tr(detect(Path(p)).label)
            except OSError:
                pass
        return {"labels": labels,
                "reports": json.dumps([tr_clean(r.to_dict()) for r in self._creports], ensure_ascii=False, default=str)}

    def transfer_translated(self) -> str:
        """Nach einem Sprachwechsel: Ergebnis des letzten Übertragens in der neuen Sprache (JSON-Text)."""
        return json.dumps(tr_plan(copy.deepcopy(self._tresult or {})), ensure_ascii=False, default=str)

    # --- Dateien wählen -------------------------------------------------------------------------------------

    def version(self) -> str:
        return __version__

    def pick_files(self) -> dict[str, Any]:
        import webview

        res = self._window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=True) if self._window else None
        return expand_paths(list(res or []))

    def pick_folder(self) -> dict[str, Any]:
        import webview

        res = self._window.create_file_dialog(webview.FileDialog.FOLDER) if self._window else None
        return expand_paths(list(res or []))

    def expand(self, paths: list[str]) -> dict[str, Any]:
        return expand_paths([str(p) for p in paths or []])

    # --- Analyse --------------------------------------------------------------------------------------------

    def inspect(self, path: str) -> str:
        """Analysiert eine Datei. Rückgabe als JSON-Text (Werte, die kein JSON sind, werden zu Text)."""
        try:
            with self._lock, progress.track("anzeigen"):
                report = inspect_path(path, self._options)
                self._counter += 1
                rid = str(self._counter)
                self._reports[rid] = report
                payload = tr_report(report_payload(report))
        except Exception as e:  # Oberfläche zeigt den Fehler an der Datei
            return json.dumps({"error": f"{type(e).__name__}: {e}"}, ensure_ascii=False)
        return json.dumps({"id": rid, "report": payload}, ensure_ascii=False, default=str)

    def preview_large(self, rid: str) -> str:
        """Große Vorschau (JPEG als data:-URL) einer untersuchten Datei für die Großansicht; "" = keine.

        Nur für Dateien, die in dieser Sitzung untersucht wurden (kein beliebiger Pfad)."""
        report = self._reports.get(str(rid))
        return _large_preview(Path(report.path)) if report is not None and report.path else ""

    def clean_preview_large(self, source: str, output: str, which: str) -> str:
        """Große Vorschau von Original (``which="before"``) oder Kopie eines in diesem Durchlauf bereinigten Paars."""
        if not any(r.source == source and r.output == output for r in self._creports if r.output):
            return ""
        return _large_preview(Path(output if which == "after" else source))

    def forget(self, rid: str) -> None:
        self._reports.pop(str(rid), None)

    def hexdump(self, rid: str, offset: int = 0, length: int = 512) -> dict[str, Any]:
        """Hex-Ansicht eines Ausschnitts der (obersten) Datei, direkt vom Datenträger gelesen."""
        report = self._reports.get(str(rid))
        if report is None or not report.path:
            return {"error": tr("Datei nicht mehr verfügbar")}
        offset, length = max(0, int(offset)), max(16, min(int(length), HEX_MAX))
        try:
            with open(report.path, "rb") as fh:
                fh.seek(offset)
                data = fh.read(length)
        except OSError as e:
            return {"error": f"{tr('Datei lässt sich nicht lesen:')} {e}"}
        return {"text": hexdump(data, offset), "offset": offset, "length": len(data), "size": report.size}

    # --- Export ---------------------------------------------------------------------------------------------

    def export(self, rid: str, kind: str) -> dict[str, Any]:
        """Bericht als HTML, JSON oder Text speichern (Speichern-Dialog). Nur auf ausdrücklichen Klick."""
        report = self._reports.get(str(rid))
        if report is None:
            return {"error": tr("Bericht nicht mehr verfügbar")}
        return self._save(Path(report.name).stem or tr("bericht"), kind, lambda ext: render_export(report, ext))

    def _save(self, name: str, kind: str, render: Callable[[str], str]) -> dict[str, Any]:
        """Speichern-Dialog für alle Berichte; ``render`` liefert den Inhalt erst, wenn ein Ziel gewählt ist."""
        import webview

        ext = kind if kind in SAVE_TYPES else "html"
        res = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename=f"{name}.remmeta.{ext}",
                                              file_types=(SAVE_TYPES[ext],)) if self._window else None
        if not res:
            return {"cancelled": True}
        target = res if isinstance(res, str) else res[0]
        try:
            Path(target).write_text(render(ext), encoding="utf-8")
        except OSError as e:
            return {"error": f"{tr('Speichern fehlgeschlagen:')} {e}"}
        return {"path": target}

    def selftest_done(self, result: dict) -> None:
        """Nur im Selbsttest: Ergebnis der Oberfläche übernehmen und das Fenster schließen."""
        if self._selftest is None:
            return
        self._selftest.update(result if isinstance(result, dict) else {"raw": result})
        if self._window:
            self._window.destroy()

    # --- Übertragen (PLAN-UEBERTRAGEN.md Abschnitt 4) -----------------------------------------------------

    def pick_one(self) -> str | None:
        """Eine einzelne Datei wählen (für die Felder Quelle/Ziel)."""
        import webview

        res = self._window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=False) if self._window else None
        return str(res[0]) if res else None

    def pick_dir(self) -> str | None:
        """Einen Ordner wählen (Google-Fotos-Export)."""
        import webview

        res = self._window.create_file_dialog(webview.FileDialog.FOLDER) if self._window else None
        return str(res[0]) if res else None

    def transfer_info(self, path: str) -> dict[str, Any]:
        """Kurzinfo für ein Drop-Feld (Name, Ordner, Typ, Größe). Liest nur den Dateikopf."""
        from ..core.detect import detect

        p = Path(path)
        if not p.is_file():
            return {"error": tr("Keine Datei (Ordner werden hier nicht unterstützt).")}
        try:  # gesperrte/unlesbare Datei: Meldung im Feld statt einer Ausnahme, die die Oberfläche nicht abfängt
            kind = detect(p)
            size = p.stat().st_size
        except OSError as e:
            return {"error": f"{type(e).__name__}: {e}"}
        return {"path": str(p.absolute()), "name": p.name, "folder": str(p.parent), "label": tr(kind.label),
                "size": size}

    def transfer_order(self, paths: list[str]) -> list[str]:
        """Zwei Dateien auf einmal: die mit dem älteren Aufnahme- bzw. Erstelldatum wird Quelle."""
        from ..core import filetimes
        from ..core.exiftool import ExifToolError, shared
        from ..transfer.plan import READ_ARGS, source_moment

        def key(p: str) -> int:
            try:
                ft = filetimes.read(p)  # vor dem Lesen des Inhalts (Zugriffszeit)
                with self._lock:
                    m = source_moment(shared().read(p, args=READ_ARGS, numeric=True), "create")
                if m:
                    return m.epoch_ns()
                return min(x for x in (ft.created, ft.modified) if x is not None)
            except (OSError, ExifToolError, ValueError):
                return 0

        return sorted(paths[:2], key=key)

    def transfer_plan(self, source: str, target: str, preset: str = "datum", fs_mode: str = "quelle",
                      clear_empty: bool = False) -> str:
        """Liest Quelle und Ziel und liefert die Feldliste (JSON-Text). Ändert nichts. ``clear_empty``: Gruppen, die
        in der Quelle leer sind, im Ziel löschen."""
        from ..transfer import build_plan
        from ..transfer.fields import PRESET_LABELS, PRESETS

        self._tplan_run += 1
        run = self._tplan_run
        self._tplan = None  # die alte Liste darf ab jetzt nicht mehr geschrieben werden
        try:
            with self._lock:
                plan = build_plan(source, target, preset=preset if preset in PRESETS else "datum", fs_mode=fs_mode,
                                  clear_empty=bool(clear_empty))
        except Exception as e:
            return json.dumps({"error": f"{type(e).__name__}: {e}"}, ensure_ascii=False)
        if run == self._tplan_run:
            self._tplan = plan
            self._tresult = None
        return json.dumps(tr_plan(_plan_payload(plan) | {"presets": PRESETS, "preset_labels": PRESET_LABELS}),
                          ensure_ascii=False, default=str)

    def transfer_fs_mode(self, key: str, mode: str) -> dict[str, Any]:
        """Dateidaten einer Zeile aus der Quelle oder = Aufnahmedatum."""
        from ..transfer import set_fs_mode

        plan = getattr(self, "_tplan", None)
        if plan is None:
            return {"error": tr("Keine Feldliste geladen")}
        set_fs_mode(plan, key, mode)
        row = plan.row(key)
        return tr_row(row.to_dict()) if row else {"error": tr("Feld unbekannt")}

    def transfer_apply(self, selection: dict) -> str:
        """Schreibt die gewählten Felder ins Ziel (direkt, atomar) und liefert das nachgeprüfte Ergebnis. ``backup`` in der
        Auswahl: vorher sichern? Fehlt die Angabe, gilt die gespeicherte Einstellung."""
        from ..transfer import apply_plan

        plan = getattr(self, "_tplan", None)
        if plan is None:
            return json.dumps({"error": tr("Keine Feldliste geladen")}, ensure_ascii=False)
        rows = (selection or {}).get("rows") or {}
        for r in plan.rows:
            sel = rows.get(r.key)
            r.selected = bool(sel and sel.get("selected")) and r.usable
            off = set((sel or {}).get("off") or [])
            for a in r.actions:
                a.selected = r.selected and a.target not in off
        try:
            with self._lock, progress.track("uebertragen"):
                res = apply_plan(plan, backup=_wants_backup(selection))
        except Exception as e:
            return json.dumps({"error": f"{type(e).__name__}: {e}"}, ensure_ascii=False)
        if res.backup:
            self._backups.add(str(res.backup))
        self._tplan = None  # Ziel hat sich geändert: für einen neuen Versuch neu einlesen
        self._tresult = _plan_payload(plan) | {
            "result": {"message": res.message, "errors": res.errors, "warnings": res.warnings, "notes": res.notes,
                       "ok": res.ok, "partial": res.partial, "failed": res.failed, "exit": res.exit_code,
                       "backup": str(res.backup) if res.backup else ""}}
        return self.transfer_translated()

    # Viele Dateien: eine Quelle auf viele Ziele, Datum/Ort ändern, Google-Fotos-Export (transfer/batch.py)

    def batch_add(self, paths: list[str]) -> dict[str, Any]:
        """Dateien (Ordner rekursiv, ohne frühere Sicherungen) mit Typ und Größe; ``writable``: kann Metadaten aufnehmen.
        Ändert nichts."""
        from ..core.detect import detect
        from ..transfer.fields import zielart

        found = expand_paths([str(p) for p in paths or []], backups=False)
        files = []
        for p in found["files"]:
            try:
                kind = detect(Path(p))
                files.append({"path": p, "name": Path(p).name, "label": tr(kind.label), "writable": zielart(kind.kind) is not None,
                              "size": Path(p).stat().st_size})
            except OSError as e:
                files.append({"path": p, "name": Path(p).name, "label": f"{tr('nicht lesbar')} ({e.strerror or e})", "writable": False})
        return {"files": files, "skipped": found["skipped"], "backups": found["backups"]}

    def batch_scan(self, folder: str) -> dict[str, Any]:
        """Google-Fotos-Export: Fotos und Videos mit ihren JSON-Dateien zuordnen. Ändert nichts."""
        from ..transfer.takeout import scan

        p = Path(folder)
        if not p.is_dir():
            return {"error": tr("Bitte den Ordner des Google-Fotos-Exports wählen (entpackt).")}
        try:
            found = scan(p)
        except OSError as e:
            return {"error": f"{type(e).__name__}: {e}"}
        self._batch.sidecars = {str(f.absolute()): s for f, s in found.pairs}
        res = self.batch_add([str(f) for f, _ in found.pairs[:MAX_FILES]])
        return res | {"folder": str(p.absolute()), "skipped": max(0, len(found.pairs) - MAX_FILES),
                      "without": [f.name for f in found.without[:200]], "without_count": len(found.without)}

    def batch_preview(self, mode: str, paths: list[str], params: dict) -> str:
        """Vorher/nachher je Datei und Eingabefehler (JSON-Text). Ändert nichts."""
        from ..transfer import job

        try:
            j, errors = job(mode, params or {})
            with self._lock:
                rows = [self._batch.preview(p, j) for p in paths or []]
        except Exception as e:
            return json.dumps({"error": f"{type(e).__name__}: {e}"}, ensure_ascii=False)
        return json.dumps(tr_batch({"ready": j is not None, "errors": errors, "rows": rows}), ensure_ascii=False, default=str)

    def batch_apply(self, mode: str, path: str, params: dict) -> str:
        """Eine Datei ändern (direkt, atomar) und nachprüfen (JSON-Text). ``backup`` in ``params`` wie bei ``transfer_apply``."""
        from ..transfer import job, result_dict

        try:
            j, errors = job(mode, (params or {}) | {"backup": _wants_backup(params)})
            if j is None:
                return json.dumps({"error": tr(next(iter(errors.values()), "Nichts ausgewählt."))}, ensure_ascii=False)
            with self._lock, progress.track("uebertragen"):
                row = result_dict(*self._batch.run(path, j))
            if row.get("backup"):
                self._backups.add(row["backup"])
        except Exception as e:
            return json.dumps({"error": f"{type(e).__name__}: {e}"}, ensure_ascii=False)
        return json.dumps(tr_batch({"rows": [row]})["rows"][0], ensure_ascii=False, default=str)

    # --- Bereinigen (PLAN.md Abschnitt 7) ------------------------------------------------------------------

    def clean_list(self, paths: list[str]) -> dict[str, Any]:
        """Dateien (Ordner rekursiv) mit Typ und ob sie schon bereinigt werden können. Ändert nichts."""
        from ..core.detect import detect
        from ..core.pipeline import collect
        from ..handlers import handler_for

        files: list[dict[str, Any]] = []
        seen: set[str] = set()
        skipped = 0
        for f, rel in collect([str(p) for p in paths or []]):
            key = os.path.normcase(str(f.absolute()))
            if key in seen:
                continue
            if len(files) >= MAX_FILES:
                skipped += 1
                continue
            seen.add(key)
            try:
                kind = detect(f)
                label, ok, size = tr(kind.label), handler_for(kind) is not None, f.stat().st_size
            except OSError as e:
                label, ok, size = f"{tr('nicht lesbar')} ({e.strerror or e})", False, None
            files.append({"path": str(f.absolute()), "rel": str(rel), "name": f.name, "label": label,
                          "supported": ok, "size": size})
        return {"files": files, "skipped": skipped}

    def clean_pick_out(self) -> str | None:
        """Zielordner für die bereinigten Kopien wählen."""
        import webview

        res = self._window.create_file_dialog(webview.FileDialog.FOLDER) if self._window else None
        return str(res[0]) if res else None

    def clean_one(self, path: str, rel: str, index: int, options: dict) -> str:
        """Eine Datei bereinigen (Kopie anlegen, Original nur lesen). Rückgabe: Bericht als JSON-Text."""
        from ..core.pipeline import CleanOptions, clean_file
        from ..core.report import SKIPPED, CleanReport
        from ..handlers import Options

        o = options or {}
        opts = CleanOptions(out_dir=Path(o["out"]) if o.get("out") else None, rename=bool(o.get("rename")),
                            fixed_time=bool(o.get("fixed_time")), handler=Options(paranoid=bool(o.get("paranoid"))))
        try:
            with self._lock, progress.track("bereinigen"):
                rep = clean_file(Path(path), opts, rel_dir=Path(rel or ""), index=max(1, int(index)),
                                 written={Path(r.output) for r in self._creports if r.output and r.status != SKIPPED})
        except Exception as e:  # unerwartet: als Fehler dieser Datei zeigen, die übrigen laufen weiter
            rep = CleanReport(str(path), error=f"{type(e).__name__}: {e}")
        self._creports.append(rep)
        return json.dumps(tr_clean(rep.to_dict()), ensure_ascii=False, default=str)

    def clean_previews(self, source: str, output: str) -> dict[str, str]:
        """Kleine Vorschaubilder von Original und Kopie für den Vorher/Nachher-Vergleich ("" = keine Vorschau).

        Nur für Dateien, die in diesem Durchlauf bereinigt wurden (kein beliebiger Pfad)."""
        from ..core.detect import detect
        from ..inspect.special.images import make_preview

        if not any(r.source == source and r.output == output for r in self._creports if r.output):
            return {"before": "", "after": ""}

        def one(p: str) -> str:
            path = Path(p)
            try:
                if detect(path).family not in ("image", "raw") or not 0 < path.stat().st_size <= 512 * 1024 * 1024:
                    return ""
            except OSError:
                return ""
            return make_preview(path, PREVIEW_CLEAN)

        return {"before": one(source), "after": one(output)}

    def clean_reset(self) -> None:
        self._creports = []

    def clean_export(self, kind: str) -> dict[str, Any]:
        """Bericht aller bereinigten Dateien speichern (Speichern-Dialog). Enthält die entfernten Werte."""
        from ..core.report import to_json, to_text
        from .reports import clean_html

        if not self._creports:
            return {"error": tr("Noch nichts bereinigt")}
        make = {"html": clean_html, "json": to_json, "txt": to_text}
        return self._save(tr("bereinigt"), kind, lambda ext: make[ext](self._creports))

    def transfer_export(self, kind: str, table: dict[str, Any]) -> dict[str, Any]:
        """Ergebnistabelle von „Übertragen“ speichern (Speichern-Dialog); Aufbau von ``table``: ``ui/reports.py``."""
        from .reports import table_html, table_json, table_text

        make = {"html": table_html, "json": table_json, "txt": table_text}
        return self._save(re.sub(r'[\\/:*?"<>|]', "_", str(table["name"])), kind, lambda ext: make[ext](table))

    # --- Sonstiges ------------------------------------------------------------------------------------------

    def open_link(self, url: str) -> bool:
        """Öffnet einen angezeigten Link im Standardbrowser (nur auf Klick des Nutzers, nur http/https)."""
        if not isinstance(url, str) or not url.startswith(("https://", "http://")) or any(c in url for c in "\r\n "):
            return False
        return webbrowser.open(url)


def _wants_backup(given: dict | None) -> bool:
    """Die Oberfläche schickt mit, was beim Start des Vorgangs galt; sonst zählt die gespeicherte Einstellung."""
    want = (given or {}).get("backup")
    return want if isinstance(want, bool) else settings.load()["backup"] == "on"


def _plan_payload(plan) -> dict[str, Any]:
    def side(s) -> dict[str, Any]:
        num = s.num or {}
        dur = num.get("QuickTime:Duration") or num.get("Composite:Duration")
        w = num.get("File:ImageWidth") or num.get("QuickTime:ImageWidth") or num.get("Track1:ImageWidth")
        hgt = num.get("File:ImageHeight") or num.get("QuickTime:ImageHeight") or num.get("Track1:ImageHeight")
        return {"path": str(s.path), "name": s.path.name, "folder": str(s.path.parent), "label": s.kind.label,
                "size": s.path.stat().st_size if s.path.is_file() else None, "duration": dur,
                "dims": f"{w} × {hgt}" if w and hgt else "", "writable": s.za is not None, "error": s.error}

    return {"error": plan.error, "hints": plan.hints, "preset": plan.preset, "source": side(plan.source),
            "target": side(plan.target), "rows": [r.to_dict() for r in plan.rows],
            "create": plan.create.show() if plan.create else "", "clear_empty": plan.clear_empty}


def _strip_images(node: dict) -> dict:
    """Vorschaubilder gehören nicht in den JSON-Export (nur Ballast, und es wären Bilddaten des Nutzers).
    Die Abschnitte auch nicht: sie verweisen nur per Position auf ``groups`` und dienen der Anzeige."""
    node.pop("preview", None)
    node.pop("sections", None)
    node.get("summary", {}).pop("pairs", None)
    for c in node.get("children", []):
        _strip_images(c)
    return node


def export_json(report: Report) -> str:
    data = {"remmeta": __version__, "erstellt": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "bericht": _strip_images(tr_report(report_payload(report)))}
    return json.dumps(data, ensure_ascii=False, indent=2, default=str)


def render_export(report: Report, kind: str) -> str:
    """Bericht einer Datei als ``html``, ``json`` oder ``txt`` (alles vollständig, ohne Kürzungen)."""
    if kind == "html":
        from ..inspect.export_html import render_html

        return render_html(report)
    if kind == "txt":
        from ..inspect.render import render_text

        return render_text(report, full=True, children_full=True) + "\n"
    return export_json(report)


def write_export(report: Report, target: str | os.PathLike[str], kind: str) -> None:
    Path(target).write_text(render_export(report, kind), encoding="utf-8")
