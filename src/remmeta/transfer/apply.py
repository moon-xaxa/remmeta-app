"""Gewählte Felder ins Ziel schreiben, nachprüfen, Dateisystem-Zeiten setzen (PLAN-UEBERTRAGEN.md Abschnitt 3,
Schritte 6–9).

Das Ziel wird **direkt** verändert (Ausnahme von PLAN.md Grundsatz 1, nur hier), aber atomar über ExifTool. Die
Quelle wird nur gelesen. Das Ergebnis kommt immer aus dem neu gelesenen Ziel, nie aus der Rückmeldung von ExifTool.
"""

from __future__ import annotations

import html
import os
import secrets
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from ..core import backup as backups
from ..core import filelock, filetimes, progress
from ..core.exiftool import ExifTool, ExifToolError, shared
from ..inspect.special import empty
from ..inspect.universal.ads_xattr import fs_extras
from . import audiotags
from .plan import (READ_ARGS, Action, Moment, Row, TransferPlan, _gps, _summary, gps_text, has_makernotes, show,
                   show_ns, target_keys)

GPS_TOL = 1e-5  # Grad, etwa 1 m
ALT_TOL = 0.5  # Meter


@dataclass
class TransferResult:
    plan: TransferPlan
    written: bool = False  # ExifTool hat das Ziel ersetzt
    backup: Path | None = None  # Sicherung des Ziels von vor dem Schreiben
    times_set: bool = False
    ok: int = 0
    partial: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def message(self) -> str:
        if self.errors and not (self.ok or self.partial):
            return "Nichts übertragen: " + self.errors[0]
        total = self.ok + self.partial + self.failed
        if total == 0:
            return "Nichts ausgewählt."
        if self.ok == total:
            return f"Alle {total} Felder übernommen." if total > 1 else "Das Feld wurde übernommen."
        return f"{self.ok} von {total} Feldern übernommen" + (
            f", {self.partial} teilweise" if self.partial else "") + (
            f", {self.failed} nicht" if self.failed else "") + "."

    @property
    def exit_code(self) -> int:
        if self.failed == 0 and self.partial == 0 and not self.errors and self.ok:
            return 0
        return 1 if self.ok or self.partial else 2


def build_args(plan: TransferPlan) -> list[str]:
    actions = plan.selected_actions()
    copies = [a for a in actions if a.conv in ("copy", "makernotes")]
    explicit = [a for a in actions if a.conv not in ("copy", "makernotes")]
    args: list[str] = ["-api", "QuickTimeUTC"]
    if copies:
        args += ["-TagsFromFile", os.fspath(plan.source.path)]
        for a in copies:
            if a.conv == "makernotes":
                args.append("-MakerNotes")
                continue
            # Gleichnamiges Tag: Rohwert kopieren („#“). Ohne „#“ kopiert ExifTool den Anzeigewert, und der ist
            # teils gerundet (Brennweite 4.15 → „4.2 mm“ → 4.2; TB1d2). „#“ auf beiden Seiten: Sonst deutet ExifTool den
            # Rohwert als Anzeigetext, und Auswahlwerte gehen verloren oder werden falsch (Lichtquelle 0 → 23).
            raw = "#" if a.target.rpartition(":")[2].lower() == a.source_key.rpartition(":")[2].lower() else ""
            args.append(f"-{a.target}{raw}<{a.source_key}{raw}")
    # Zeilenumbrüche (mehrzeilige Beschreibung) gehen nur maskiert durch die Leitung zu ExifTool
    masked = any("\n" in a.value or "\r" in a.value for a in explicit)
    if masked:
        args.insert(0, "-E")
    for a in explicit:
        value = html.escape(a.value).replace("\r", "&#13;").replace("\n", "&#10;") if masked else a.value
        args.append(f"-{a.target}{'#' if a.numeric else ''}={value}")
    return args


def apply_plan(
    plan: TransferPlan,
    *,
    et: ExifTool | None = None,
    recent_seconds: float = filelock.RECENT_SECONDS,
    backup: bool = False,
) -> TransferResult:
    """``backup``: vorher eine Sicherung neben dem Ziel anlegen. Geht das nicht, bleibt das Ziel unverändert."""
    et = et or shared()
    res = TransferResult(plan)
    if plan.error:
        res.errors.append(plan.error)
        return res
    actions = plan.selected_actions()
    fs_rows = plan.selected_fs()
    if not actions and not fs_rows:
        return res
    tgt = plan.target.path
    msg = filelock.check(tgt, recent_seconds=recent_seconds)
    if not msg and actions:
        progress.expect((backup + _passes(plan)) * _size(tgt))
    if backup and not msg:
        try:
            res.backup = backups.create(tgt)
        except backups.BackupError as e:
            msg = f"Sicherung nicht angelegt: {str(e).rstrip('.')}. Die Datei wurde nicht verändert."
    if msg:
        res.errors.append(msg)
        _mark_all(plan, "fail", msg)
        res.failed = sum(1 for r in plan.rows if r.selected and r.usable)
        return res
    try:
        _write(plan, actions, fs_rows, et, res)
    finally:
        if res.backup and not res.written and backups.discard_if_unused(res.backup, tgt):
            res.backup = None
    return res


def _write(plan: TransferPlan, actions: list[Action], fs_rows: list[Row], et: ExifTool, res: TransferResult) -> None:
    tgt = plan.target.path
    before = plan.target.num
    extras = fs_extras(tgt) if actions else {}
    if actions and audiotags.zielart(plan.target.kind.kind):
        _write_audio(plan, actions, res)
        if res.written:
            _verify_infile(plan, et, before, res)
        else:
            for a in actions:
                a.status, a.reason = "fail", a.reason or (res.errors[0] if res.errors else "nicht geschrieben")
    elif actions:
        try:
            wr = _write_exiftool(plan, et)
        except ExifToolError as e:
            wr = None
            res.errors.append(f"ExifTool: {e}")
        if wr is not None:
            if not wr.ok:
                text = "; ".join(_explain(e, tgt) for e in wr.errors) or "ExifTool hat nichts geschrieben"
                if any(filelock.is_locked_error(tgt, e) for e in wr.errors):
                    text = filelock.MSG_OPEN
                res.errors.append(text)
            res.written = wr.updated > 0
            res.warnings += _assign_warnings(actions, wr.warnings)
        if res.written:
            _verify_infile(plan, et, before, res)
        else:
            for a in actions:
                a.status, a.reason = "fail", a.reason or (res.errors[0] if res.errors else "nicht geschrieben")
        if res.written and plan.target.kind.kind == "pdf":
            res.notes.append("PDF: ExifTool hängt Änderungen an; alte Werte bleiben im Inneren der Datei erhalten.")
    if res.written and extras:
        _note_lost_extras(extras, fs_extras(tgt), res)

    # Dateisystem-Zeiten zuletzt (das Schreiben in die Datei hat das Änderungsdatum berührt)
    if fs_rows and (res.written or not actions):
        _set_fs(plan, fs_rows, res)
    elif fs_rows:
        for r in fs_rows:
            r.status, r.result = "fail", "nicht gesetzt, weil das Schreiben in die Datei scheiterte"

    for r in plan.rows:
        if not (r.selected and r.usable):
            continue
        if not r.fs_which:
            _row_status(r)
        res.ok += r.status == "ok"
        res.partial += r.status == "partial"
        res.failed += r.status == "fail"


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:  # der Fehler fällt gleich beim Schreiben auf und wird dort gemeldet
        return 0


def _passes(plan: TransferPlan) -> int:
    """So oft geht das Schreiben durch die ganze Datei (für den Fortschritt)."""
    return 3 if plan.target.kind.kind in audiotags.ZIELARTEN["matroska"] else 1  # Matroska: schreiben, zweimal prüfen


def _write_exiftool(plan: TransferPlan, et: ExifTool):
    """ExifTool lehnt Dateien mit falscher Endung ab (Google-Export: JPEG mit Endung .HEIC). Dann in einer Kopie mit
    richtiger Endung im selben Ordner schreiben und das Ziel erst bei Erfolg ersetzen."""
    tgt, exts = plan.target.path, plan.target.kind.extensions
    args = build_args(plan)
    with progress.watching(f"{tgt}_exiftool_tmp", _size(tgt)):
        first = et.write(tgt, args)
    if first.updated or not exts or not any("looks more like" in e for e in first.errors):
        return first
    tmp = tgt.with_name(f".remmeta-{secrets.token_hex(4)}.remmeta-tmp.{exts[0]}")
    try:
        with open(tgt, "rb") as src, open(tmp, "xb") as dst:
            shutil.copyfileobj(src, dst, 1 << 20)
        wr = et.write(tmp, args)
        if wr.updated and wr.ok:
            if os.name != "nt":  # Zugriffsrechte behalten (neue Dateien dürfen sonst oft alle lesen)
                shutil.copymode(tgt, tmp)
            os.replace(tmp, tgt)
            if fs := plan.target.fs:
                filetimes.set_times(tgt, created=fs.created if filetimes.can_set_created() else None, modified=fs.modified)
        elif wr.updated:
            wr.updated = 0
        return wr
    except OSError as e:
        raise ExifToolError(str(e)) from e
    finally:
        tmp.unlink(missing_ok=True)


def _write_audio(plan: TransferPlan, actions: list[Action], res: TransferResult) -> None:
    """Eigener Schreiber (Ü4a): Werte, die das Ziel nicht aufnehmen kann, scheitern einzeln."""
    tgt = plan.target.path
    fields: dict[str, object] = {}
    for a in actions:
        name = audiotags.field_name(a.target)
        if a.conv == "delete":  # „auch leere Felder löschen“
            fields[name] = None
            continue
        if a.conv == "utc":  # Matroska Info/DateUTC: Zeitpunkt in Nanosekunden seit 1970 (UTC)
            fields[name] = a.expect.epoch_ns()
            continue
        if a.conv == "copy":  # lesbarer Wert wie bei ExifTools -ZIEL<QUELLE (z. B. Genre „Other“ statt 12)
            a.expect = plan.source.disp.get(a.source_key, a.expect)
        value = a.value or a.expect
        if problem := audiotags.problem(plan.target.za, value):
            a.reason = problem
            continue
        fields[name] = value
        if a.conv == "copy":
            a.expect = audiotags.expected(plan.target.za, value)
    if not fields:
        res.errors.append(next((a.reason for a in actions if a.reason), "nichts zu schreiben"))
        return
    try:
        audiotags.write_file(tgt, plan.target.kind.kind, fields)
        res.written = True
    except audiotags.TagWriteError as e:
        res.errors.append(str(e))
    except PermissionError:
        res.errors.append(filelock.MSG_OPEN)  # unter Windows: Ziel in einem anderen Programm geöffnet
    except OSError as e:
        res.errors.append(f"Schreiben fehlgeschlagen: {e}")


# Bekannte Zusatzdaten im Dateisystem, verständlich benannt (sonst der Rohname)
_EXTRA_NAMES = {
    "Zone.Identifier": "Herkunftsvermerk (Zone.Identifier: Datei stammt aus dem Internet)",
    "com.apple.quarantine": "Download-Markierung (com.apple.quarantine)",
    "com.apple.metadata:kMDItemWhereFroms": "Download-Adresse (kMDItemWhereFroms)",
    "com.apple.metadata:_kMDItemUserTags": "Finder-Tags",
    "com.apple.metadata:kMDItemFinderComment": "Finder-Kommentar",
    "com.apple.FinderInfo": "Finder-Infos (z. B. Farbmarkierung)",
}


def _note_lost_extras(before: dict[str, int], after: dict[str, int], res: TransferResult) -> None:
    """Hinweis, wenn beim Schreiben Zusatzdaten verloren gingen, die nur im Dateisystem an der Datei hingen (ADS,
    xattrs). ExifTool und die eigenen Schreiber legen eine neue Datei an und ersetzen damit das Ziel."""
    lost = [_EXTRA_NAMES.get(n, n) for n in before if n not in after]
    if lost:
        res.notes.append("Beim Schreiben gingen Zusatzdaten verloren, die nur im Dateisystem an der Datei hingen "
                         "(nicht in der Datei selbst): " + ", ".join(lost) + ". Am Inhalt ändert das nichts; "
                         "Finder-Tags o. Ä. bei Bedarf neu setzen.")


def _mark_all(plan: TransferPlan, status: str, reason: str) -> None:
    for r in plan.rows:
        if r.selected and r.usable:
            r.status, r.result = status, reason
            for a in r.actions:
                if a.selected:
                    a.status, a.reason = status, reason


# Bekannte ExifTool-Fehler beim Schreiben, verständlich auf Deutsch (Rest bleibt englisch mit „ExifTool:“ davor)
_EXIFTOOL_ERRORS = (
    ("outside media data", "Die Datei ist ungewöhnlich aufgebaut: Ton- oder Bilddaten liegen außerhalb des "
                           "eigentlichen Datenblocks. ExifTool verändert sie deshalb nicht, damit nichts beschädigt "
                           "wird."),
)


def _explain(err: str, path) -> str:
    """ExifTool-Fehler ohne angehängten Pfad („… - F:/ordner/datei.m4a“), bekannte Fälle auf Deutsch."""
    head, sep, tail = err.rpartition(" - ")
    if sep and tail.replace("\\", "/").endswith("/" + os.path.basename(os.fspath(path))):
        err = head
    for key, text in _EXIFTOOL_ERRORS:
        if key in err.lower():
            return text
    return f"ExifTool: {err}"


def _assign_warnings(actions: list[Action], warnings: list[str]) -> list[str]:
    """ExifTool-Warnungen den betroffenen Feldern zuordnen; übrige zurückgeben."""
    rest = []
    for w in warnings:
        wl = w.lower()
        hit = False
        for a in actions:
            name = a.target.partition(":")[2] or a.target
            if a.target.lower() in wl or f" {name.lower()} " in f" {wl} ":
                a.reason = w
                hit = True
        if not hit and "[minor]" not in wl:
            rest.append(w)
    return rest


def _verify_infile(plan: TransferPlan, et: ExifTool, before: dict, res: TransferResult) -> None:
    try:
        after = et.read(plan.target.path, args=READ_ARGS, numeric=True)
        disp = et.read(plan.target.path, args=READ_ARGS)
    except ExifToolError as e:
        res.errors.append(f"Das Ziel lässt sich nach dem Schreiben nicht mehr lesen: {e}")
        for a in plan.selected_actions():
            a.status, a.reason = "fail", "Ziel nicht lesbar"
        return
    mk = None
    for a in plan.selected_actions():
        if a.target == "ID3:RecordingTime" and a.conv != "delete" and not target_keys(after, a.target) and \
                (v := _id3v23_date(after)):
            # ID3v2.3 speichert das Datum in TYER/TDAT/TIME, nur auf die Minute genau
            after, disp = {**after, "ID3v2_3:RecordingTime": v}, {**disp, "ID3v2_3:RecordingTime": v}
            a.expect = Moment(a.expect.local.replace(second=0), a.expect.offset, a.expect.assumed, a.expect.origin)
        if a.conv == "makernotes" or a.target == "MakerNotes:All":
            mk = has_makernotes(plan.target.path, et) if mk is None else mk
            if a.conv == "delete":
                a.status, a.reason = ("fail", "Herstellerdaten sind noch da") if mk else ("ok", "")
                a.target_text = "entfernt" if not mk else a.target_text
            else:
                a.status, a.reason = ("ok", "") if mk else ("fail", a.reason or "nicht im Ziel gespeichert")
            continue
        if a.conv == "delete" and a.target == "ID3:RecordingTime" and _id3v23_date(after):
            a.status, a.reason = "fail", "alter Wert ist noch da"
            continue
        keys = target_keys(after, a.target)
        vals = [after[k] for k in keys if not empty(after[k])]
        if a.conv == "delete":  # alte, widersprüchliche oder (auf Wunsch) in der Quelle leere Angabe: muss weg sein
            a.status, a.reason = ("fail", "alter Wert ist noch da") if vals else ("ok", "")
            a.target_text = "entfernt" if not vals else a.target_text
            continue
        if not vals:
            a.status, a.reason = "fail", a.reason or "vom Ziel nicht gespeichert"
            continue
        bad = [v for v in vals if not _matches(a, v)]
        if bad:
            a.status, a.reason = "fail", f"Wert weicht ab: {show(bad[0])}"
        else:
            a.status, a.reason = "ok", ""
        a.target_text = next((show(disp[k]) for k in keys if not empty(disp.get(k))), a.target_text)
    if (ort := plan.row("ort")) and ort.selected:
        ort.after_text = gps_text(_gps(after))
    # Gültigkeit: Spuren und Dauer unverändert
    tracks = lambda d: {k.partition(":")[0] for k in d if k.startswith("Track")}  # noqa: E731
    if tracks(before) != tracks(after):
        res.errors.append("Die Spuren des Ziels haben sich verändert – bitte das Ziel prüfen.")
    d0, d1 = before.get("QuickTime:Duration"), after.get("QuickTime:Duration")
    try:
        if d0 is not None and d1 is not None and abs(float(d0) - float(d1)) > 0.1:
            res.errors.append("Die Dauer des Ziels hat sich verändert – bitte das Ziel prüfen.")
    except (TypeError, ValueError):
        pass


def _id3v23_date(after: dict) -> str | None:
    """Datum aus ID3v2.3 TYER (JJJJ), TDAT (TTMM laut Norm; ExifTools Sammelfeld liest MMTT) und TIME (HHMM)."""
    from ..inspect.special.timeinfo import id3v23_date

    return id3v23_date(*(after.get(f"ID3v2_3:{k}", "") for k in ("Year", "Date", "Time")))


def _matches(a: Action, value) -> bool:
    c = a.conv
    try:
        if c in ("utc", "keys", "zoned", "local", "isodate", "riffdate"):
            got = Moment.from_value(value)
            if got is None:
                return False
            exp: Moment = a.expect
            if c in ("local", "isodate", "riffdate"):
                return abs((got.local - exp.local).total_seconds()) < 1
            return got.same_as(exp)
        # IPTC-Uhrzeit: ohne Zone ergänzt ExifTool die dieses Rechners (IPTC verlangt eine)
        if c == "clock" or c == "copy" and a.target in ("IPTC:TimeCreated", "IPTC:DigitalCreationTime"):
            return str(value)[:8] == a.expect[:8] and (len(a.expect) == 8 or _norm_offset(str(value)[8:]) == _norm_offset(a.expect[8:]))
        if c == "offset":
            return _norm_offset(value) == _norm_offset(a.expect)
        if c == "gps_coords":
            parts = [float(x) for x in str(value).replace(",", " ").split()]
            lat, lon, alt = a.expect
            ok = abs(parts[0] - lat) < GPS_TOL and abs(parts[1] - lon) < GPS_TOL
            if alt is not None and len(parts) > 2:
                ok &= abs(parts[2] - alt) < ALT_TOL
            return ok
        if c in ("gps_lat", "gps_lon", "xmp_lat", "xmp_lon"):
            return abs(float(value) - a.expect) < GPS_TOL
        if c in ("gps_alt", "xmp_alt"):
            return abs(float(value) - a.expect) < ALT_TOL
        if c in ("gps_latref", "gps_lonref", "gps_altref"):
            return str(value).strip().upper()[:1] == str(a.expect).strip().upper()[:1]
    except (TypeError, ValueError, IndexError):
        return False
    return _same_value(a.expect, value)


def _norm_offset(v) -> str:
    s = str(v).strip().replace(" ", "")
    if len(s) == 5 and ":" not in s:
        s = s[:3] + ":" + s[3:]
    return s


def _same_value(exp, got) -> bool:
    if isinstance(exp, list) or isinstance(got, list):
        e = exp if isinstance(exp, list) else [exp]
        g = got if isinstance(got, list) else [got]
        return sorted(str(x).strip() for x in e) == sorted(str(x).strip() for x in g)
    me, mg = Moment.from_value(exp), Moment.from_value(got)
    if me and mg:
        return me.same_as(mg)
    try:
        fe, fg = float(exp), float(got)
        return abs(fe - fg) <= 1e-6 * max(1.0, abs(fe))
    except (TypeError, ValueError):
        pass
    return " ".join(str(exp).split()) == " ".join(str(got).split())


def _row_status(r: Row) -> None:
    sel = [a for a in r.actions if a.selected]
    oks = [a for a in sel if a.status == "ok"]
    if oks:  # „Ergebnis“: Werte im Ziel nach dem Schreiben (vorher stand hier der Wert von vor dem Schreiben)
        r.target_text = r.after_text or _summary(oks, "target_text") or r.target_text
    if r.clears and sel and len(oks) == len(sel):
        r.status, r.result, r.target_text = "ok", "gelöscht", "gelöscht"
    elif sel and len(oks) == len(sel):
        r.status, r.result = "ok", "übernommen"
    elif oks:
        r.status = "partial"
        r.result = "teilweise: " + "; ".join(f"{a.target}: {a.reason}" for a in sel if a.status != "ok")
    else:
        r.status = "fail"
        r.result = next((a.reason for a in sel if a.reason), "nicht übernommen")


def _set_fs(plan: TransferPlan, rows: list[Row], res: TransferResult) -> None:
    tgt = plan.target.path
    values = {r.fs_which: r.fs_value for r in rows if r.fs_value is not None}
    try:
        filetimes.set_times(tgt, **values)
        res.times_set = True
    except OSError as e:
        for r in rows:
            r.status, r.result = "fail", f"nicht gesetzt: {e}"
        return
    now = filetimes.read(tgt)
    for r in rows:
        want = values.get(r.fs_which)
        got = getattr(now, r.fs_which)
        if want is None or got is None:
            r.status, r.result = "fail", "vom System nicht geliefert"
        elif filetimes.matches(got, want, r.fs_which):
            r.status, r.result = "ok", "übernommen"
        else:
            r.status, r.result = "fail", f"Wert weicht ab: {show_ns(got)}"
        r.target_text = show_ns(got)

