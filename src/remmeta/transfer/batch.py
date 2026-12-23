"""Viele Dateien nacheinander: Daten einer Quelle auf viele Ziele, Datum/Ort ändern, Google-Fotos-Export.

``Batch`` merkt sich die gelesenen Metadaten für die Vorschau, damit eine geänderte Eingabe nicht alle Dateien neu liest.
Vor dem Schreiben wird jede Datei frisch gelesen.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ..core.exiftool import ExifTool, ExifToolError, shared
from .apply import TransferResult, apply_plan
from .edit import Change, edit_plan, overview, parse_place, parse_shift, parse_when, takeout_plan
from .fields import PRESETS
from .plan import Side, TransferPlan, _hints, build_plan, read_side
from .takeout import Sidecar


@dataclass(frozen=True)
class Job:
    """Was mit jeder Datei geschehen soll."""

    mode: str  # viele, aendern, google
    source: Path | None = None  # viele
    preset: str = "datum"
    clear_empty: bool = False
    change: Change = Change()  # aendern
    prefer: bool = False  # google
    backup: bool = False  # vor dem Schreiben eine Sicherung anlegen


def job(mode: str, params: dict) -> tuple[Job | None, dict[str, str]]:
    """Eingaben der Oberfläche prüfen. Gibt (Auftrag oder None, Fehler je Eingabefeld) zurück."""
    backup = params.get("backup") is True
    if mode == "viele":
        src = params.get("source")
        preset = params.get("preset")
        return (Job(mode, Path(src), preset if preset in PRESETS else "datum", bool(params.get("clear_empty")), backup=backup), {}) if src \
            else (None, {"source": "Bitte eine Quelle wählen"})
    if mode == "google":
        return Job(mode, prefer=bool(params.get("prefer")), backup=backup), {}
    errors: dict[str, str] = {}

    def value(key: str, parse):
        text = str(params.get(key) or "").strip()
        if not text:
            return None
        try:
            return parse(text)
        except ValueError as e:
            errors[key] = str(e)
            return None

    date = value("date", lambda s: parse_when(s, str(params.get("zone") or "")))
    shift = value("shift", parse_shift)
    place = value("place", parse_place)
    change = Change(date, shift, place, params.get("file_times") is not False)
    return (None if errors or change.nothing else Job("aendern", change=change, backup=backup)), errors


@dataclass
class Batch:
    et: ExifTool | None = None
    sidecars: dict[str, Sidecar] = field(default_factory=dict)  # Pfad → JSON-Datei (Google)
    _cache: dict[str, tuple[int, int, bool, Side]] = field(default_factory=dict)  # Zeit, Größe, Herstellerdaten geprüft?

    def _side(self, path: Path, *, makernotes: bool = False) -> Side:
        st = path.stat()
        old = self._cache.get(str(path))
        if old and old[:2] == (st.st_mtime_ns, st.st_size) and (old[2] or not makernotes):
            return old[3]
        side = read_side(path, self.et or shared(), check_makernotes=makernotes)
        self._cache[str(path)] = (st.st_mtime_ns, st.st_size, makernotes, side)
        return side

    def plan(self, path: str | Path, j: Job, *, fresh: bool = False) -> TransferPlan:
        p = Path(path).absolute()
        if fresh:
            self._cache.pop(str(p), None)
        if j.mode == "viele":
            assert j.source is not None
            src = j.source.absolute()
            sides = (self._side(src, makernotes=True), self._side(p, makernotes=True)) if src.is_file() and p.is_file() else None
            plan = build_plan(src, p, preset=j.preset, clear_empty=j.clear_empty, et=self.et, sides=sides)
            # „Passen die beiden zusammen?“, „vertauscht?“: bei einer Vorlage für viele Dateien nur Lärm
            pairing = _hints(plan.source, plan.target) if not plan.error else []
            plan.hints = [x for x in plan.hints if x not in pairing]
            return plan
        side = self._side(p) if p.is_file() else None
        if j.mode == "google":
            sc = self.sidecars.get(str(p))
            if sc is None:
                raise ValueError("Zu dieser Datei gibt es keine JSON-Datei")
            return takeout_plan(p, sc, prefer=j.prefer, et=self.et, side=side)
        return edit_plan(p, j.change, et=self.et, side=side)

    def preview(self, path: str | Path, j: Job | None) -> dict:
        try:
            if j is None:  # noch keine gültige Eingabe: nur zeigen, was jetzt in der Datei steht
                return overview(edit_plan(path, Change(file_times=False), et=self.et, side=self._side(Path(path).absolute())))
            return overview(self.plan(path, j))
        except (OSError, ValueError, ExifToolError) as e:
            return {"path": str(path), "name": Path(path).name, "error": str(e), "hints": []}

    def run(self, path: str | Path, j: Job) -> tuple[TransferPlan, TransferResult]:
        plan = self.plan(path, j, fresh=True)
        res = apply_plan(plan, et=self.et, backup=j.backup)
        self._cache.pop(str(Path(path).absolute()), None)
        return plan, res


def result_dict(plan: TransferPlan, res: TransferResult) -> dict:
    """Ergebnis einer Datei: ``ok``, ``partial``, ``fail`` oder ``none`` (nichts zu tun)."""
    total = res.ok + res.partial + res.failed
    status = "fail" if res.errors and not res.ok else "none" if not total else "ok" if res.ok == total and not res.errors else \
        "partial" if res.ok or res.partial else "fail"
    bad = [f"{r.label}: {r.result}" for r in plan.rows if r.selected and r.status in ("fail", "partial")]
    return overview(plan) | {"status": status, "message": res.message, "problems": res.errors + [b for b in bad if not res.errors],
                             "notes": res.notes, "warnings": res.warnings} | ({"backup": str(res.backup)} if res.backup else {})
