"""Allgemeine Engines: ExifTool, MediaInfo, ffprobe, Siegfried."""

from __future__ import annotations

import json
import re
import subprocess

from ...core import mediainfo, siegfried, tools
from ..base import Context, FileInput
from ..model import RISK_INFO, AnalyzerResult, EmbeddedItem
from ..explain import explain
from ..sensitive import CAT_PATH, CAT_PLACE, CAT_NOTE, classify
from ..special.docutil import find_paths, user_of_path

_AV = {"video", "audio"}
_EMBEDDED_IMAGE = re.compile(r"Thumbnail(Image|TIFF)$|^Preview(Image|TIFF|PNG)$|^JpgFromRaw|^OtherImage|^CoverArt|"
                             r"^Picture$|^EmbeddedImage|^MPImage\d+$|^ImageData$|^C2PAThumbnail\w*Data$")


def _has_user_path(value) -> bool:
    """Steht im Wert ein Pfad vom Rechner des Erstellers (z. B. Vorlage, Original-Datei)?"""
    if not isinstance(value, str) or len(value) < 6 or ("\\" not in value and "/" not in value):
        return False
    return any(user_of_path(p) or p.startswith("\\\\") for p in find_paths(value, 5))


def _is_empty(value) -> bool:
    """Nullwerte wie „0000:00:00 00:00:00“ oder „0 s“ verraten nichts."""
    return isinstance(value, str) and (value.strip() in ("", "0 s", "0") or value.startswith("0000:00:00"))


_NO_FIX_NOTE = "ungültig: Gerät hatte keinen Satellitenempfang"


def _groups_without_gps_fix(meta: dict) -> set[str]:
    """Gruppen, deren GPS-Werte laut Messart/Status/Genauigkeit ungültig sind (z. B. Kamera noch ohne Ortung)."""
    out = set()
    for key, value in meta.items():
        group, _, tag = key.partition(":")
        v = str(value).strip().lower()
        if (tag == "GPSMeasureMode" and v in ("unknown (0)", "0", "1", "unknown (1)")) or \
                (tag == "GPSStatus" and v.startswith(("measurement void", "v"))) or \
                (tag == "GPSHPositioningError" and v.split()[0].replace(".", "", 1).isdigit()
                 and float(v.split()[0]) >= 99):
            out.add(group)
    if out:
        sources = {k.partition(":")[0] for k in meta if k.partition(":")[2].startswith(("GPSLatitude", "GPSCoordinates"))}
        if not (sources - out - {"Composite"}):
            out.add("Composite")  # aus denselben ungültigen Werten abgeleitet
    return out


# Wie READ_ARGS, aber zusätzlich mit der Bedeutungsgruppe (Familie 2): Schlüssel „IFD0:Author:Artist“
_READ_ARGS_TOPIC = ("-j", "-a", "-u", "-G1:2", "-ee")


def split_topics(raw: dict) -> tuple[dict, dict]:
    """Trennt die Familie-2-Gruppe aus den Schlüsseln: (``Gruppe:Tag`` → Wert, ``Gruppe:Tag`` → Bedeutung).

    ExifTool lässt die zweite Gruppe weg, wenn sie gleich der ersten ist (z. B. ``ExifTool:ExifToolVersion``).
    """
    meta: dict = {}
    topics: dict = {}
    for key, value in raw.items():
        parts = key.split(":")
        if len(parts) >= 3:
            g1, g2, tag = parts[0], parts[1], ":".join(parts[2:])
        elif len(parts) == 2:
            g1, tag = parts
            g2 = g1
        else:
            meta[key] = value
            continue
        k, n = f"{g1}:{tag}", 1
        while k in meta:  # gleicher Tag in zwei Bedeutungsgruppen derselben Gruppe (selten)
            n += 1
            k = f"{g1}:{tag} ({n})"
        meta[k] = value
        topics[k] = g2
    return meta, topics


def _fix_id3v23_date(meta: dict) -> None:
    """ExifTool liest ID3v2.3 ``TDAT`` als MMTT statt TTMM (Norm) → falsches Sammeldatum („2012:28:01“; TB1d3)."""
    from ..special.timeinfo import id3v23_date

    if "Composite:DateTimeOriginal" in meta and "ID3v2_3:Date" in meta:
        v = id3v23_date(meta.get("ID3v2_3:Year"), meta.get("ID3v2_3:Date"), meta.get("ID3v2_3:Time"))
        if v:
            meta["Composite:DateTimeOriginal"] = v


class ExifToolEngine:
    name = "ExifTool"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return ctx.options.engines and ctx.exiftool is not None and f.size > 0

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        # 7z: ExifTool 13.x hängt in einer Endlosschleife, wenn der gepackte Kopf nicht ganz entpackt werden kann
        # (z. B. py7zr-Archive, beschädigte Dateien). -fast4 liest nur die Dateiangaben; den Inhalt zeigt archive2.
        # Große Torrents: ExifTool liest jede enthaltene Datei als eigene Angabe (120 000 Dateien ≈ 16 s); die
        # Torrent-Analyse zeigt dasselbe schneller.
        fast = f.kind.kind == "7z" or (f.kind.kind == "torrent" and f.size > 1 << 20)
        args = (*_READ_ARGS_TOPIC, "-fast4") if fast else _READ_ARGS_TOPIC
        meta, topics = split_topics(ctx.exiftool.read(f.path, args=args))
        _fix_id3v23_date(meta)
        f.exif = meta
        no_fix = _groups_without_gps_fix(meta)
        binary_tags: list[str] = []
        for key, value in meta.items():
            if key == "SourceFile":
                continue
            group, _, tag = key.partition(":")
            if group == "System" or (group == "ExifTool" and tag == "ExifToolVersion"):
                continue
            if group == "ExifTool":
                r.add("ExifTool: Hinweise", tag, value, key=key)
                continue
            risk, cat, warning = classify(group, tag)
            note = explain(tag, cat, risk)
            if _is_empty(value):
                risk, warning = "", ""
                note = explain(tag, cat, risk)
            elif group in no_fix and tag.startswith("GPS") and cat == CAT_PLACE:
                risk, note, warning = "", _NO_FIX_NOTE, ""
            elif risk != "warn" and group not in ("File", "Composite") and _has_user_path(value):
                risk, cat, warning = "warn", CAT_PATH, "Pfad mit Benutzername gefunden"
                note = explain(tag, cat, risk) or CAT_NOTE[CAT_PATH]
            r.add(f"ExifTool: {group}", tag, value, key=key, risk=risk, note=note, cat=cat,
                  topic=topics.get(key, ""))
            if warning and warning not in r.warnings:
                r.warnings.append(warning)
            if isinstance(value, str) and value.startswith("(Binary data") and _EMBEDDED_IMAGE.search(tag):
                binary_tags.append(tag)
        lim = ctx.options.limits
        if binary_tags and ctx.options.recurse and f.depth < lim.max_depth:
            outdir = ctx.new_temp_path("exiftool")
            outdir.mkdir()
            tags = list(dict.fromkeys(binary_tags))
            ctx.exiftool.execute("-a", "-b", "-W", str(outdir / "%g1_%t%-c.%s"), *[f"-{t}" for t in tags],
                                 str(f.path.absolute()))
            for p in sorted(outdir.iterdir()):
                size = p.stat().st_size
                ctx.extracted_total += size
                r.children.append(EmbeddedItem(p.name, f"ExifTool ({p.stem.split('_', 1)[-1]})", size, path=p))
        return r


_MI_SKIP = re.compile(r"^(other_|count|stream_identifier|streamorder|kind_of_stream|track_type|complete_name|"
                      r"folder_name|file_name|file_extension|file_last_modification|file_created|file_creation|"
                      r"proportion_of_this_stream|commercial_name$|internet_media_type|codecs_video|audio_codecs|"
                      r"format_extensions|isstreamable|header_size|data_size|footer_size)")


class MediaInfoEngine:
    name = "MediaInfo"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return ctx.options.engines and f.kind.family in _AV

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        data = mediainfo.read(f.path)
        tracks = data.get("tracks", [])
        counts: dict[str, int] = {}
        for t in tracks:
            counts[t.get("track_type", "?")] = counts.get(t.get("track_type", "?"), 0) + 1
        seen: dict[str, int] = {}
        for t in tracks:
            tt = t.get("track_type", "?")
            seen[tt] = seen.get(tt, 0) + 1
            group = f"MediaInfo: {tt}" + (f" #{seen[tt]}" if counts[tt] > 1 else "")
            for k, v in t.items():
                if _MI_SKIP.match(k) or v in (None, ""):
                    continue
                risk, cat, warning = classify("MediaInfo", k.replace("_", ""))
                note = explain(k.replace("_", ""), cat, risk)
                if k == "title" and tt != "General":
                    # Name der Spur, vom Gerät/Programm vergeben (z. B. „GoPro AVC“, „Core Media Video“)
                    risk, cat, warning, note = RISK_INFO, "", "", "Name der Spur, meist vom Gerät oder Programm vergeben"
                r.add(group, k, v, key=k, risk=risk, note=note, cat=cat, topic=tt)
                if warning and warning not in r.warnings:
                    r.warnings.append(warning)
        return r


class FfprobeEngine:
    name = "ffprobe"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return ctx.options.engines and f.kind.family in _AV and f.kind.kind != "midi"  # MIDI kennt ffprobe nicht

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        proc = tools.run("ffprobe", ["-v", "error", "-print_format", "json", "-show_format", "-show_streams",
                                     "-show_chapters", "-show_programs", f.path.absolute()], timeout=120)
        try:
            data = json.loads(proc.stdout.decode("utf-8", "replace") or "{}")
        except json.JSONDecodeError as e:
            raise RuntimeError(f"ffprobe lieferte kein JSON: {e}") from e
        if not data and proc.stderr:
            raise RuntimeError(proc.stderr.decode("utf-8", "replace").strip()[:300])
        f.probe = data
        fmt = data.get("format", {})
        g = "ffprobe: Container"
        for k in ("format_name", "format_long_name", "duration", "bit_rate", "nb_streams", "probe_score"):
            if k in fmt:
                r.add(g, k, fmt[k], topic="Container")
        self._tags(r, g, fmt.get("tags", {}), "Container")
        for s in data.get("streams", []):
            ctype = s.get("codec_type", "?")
            g = f"ffprobe: Spur {s.get('index')} ({ctype})"
            for k in ("codec_name", "codec_long_name", "codec_tag_string", "profile", "width", "height",
                      "pix_fmt", "r_frame_rate", "sample_rate", "channels", "channel_layout", "duration",
                      "bit_rate", "nb_frames"):
                if k in s:
                    r.add(g, k, s[k], topic=ctype)
            disp = [k for k, v in s.get("disposition", {}).items() if v]
            if disp:
                r.add(g, "disposition", ", ".join(disp), topic=ctype)
            self._tags(r, g, s.get("tags", {}), ctype)
            if ctype == "data":
                r.warnings.append(f"Datenspur {s.get('index')} ({s.get('codec_tag_string', '?')}): kann GPS/"
                                  "Telemetrie enthalten")
            elif ctype == "attachment":
                r.warnings.append(f"Anhang in Spur {s.get('index')} ({s.get('tags', {}).get('filename', '?')})")
            elif "attached_pic" in disp:
                r.warnings.append("Eingebettetes Cover-Bild")
        for c in data.get("chapters", []):
            r.add("ffprobe: Kapitel", str(c.get("id")), c.get("tags", {}).get("title", "") +
                  f" ({c.get('start_time')}–{c.get('end_time')} s)", topic="Container")
        return r

    @staticmethod
    def _tags(r: AnalyzerResult, group: str, tags: dict, topic: str) -> None:
        for k, v in tags.items():
            name = k.replace("_", "").replace("com.apple.quicktime.", "")
            risk, cat, warning = classify("ffprobe", name)
            if "location" in k.lower() or k.lower() in ("xyz", "location-eng"):
                risk, cat, warning = "warn", CAT_PLACE, "Standortangaben (GPS/Ort) vorhanden"
            note = explain(name, cat, risk)
            if k.lower() in ("title", "handler_name") and topic != "Container":
                # Name der Spur, vom Gerät/Programm vergeben (z. B. „GoPro AVC“, „Core Media Video“)
                risk, cat, warning, note = RISK_INFO, "", "", "Name der Spur, meist vom Gerät oder Programm vergeben"
            r.add(group, f"Tag {k}", v, key=k, risk=risk, note=note, cat=cat, topic=topic)
            if warning and warning not in r.warnings:
                r.warnings.append(warning)


class SiegfriedEngine:
    name = "Siegfried"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        # 0,15 s pro Aufruf: nur für die oberste Datei und für eingebettete, die wir selbst nicht erkennen
        return ctx.options.engines and f.size > 0 and (f.is_top or f.kind.kind in ("unknown", "text"))

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        try:
            res = siegfried.identify(f.path)
        except (tools.ToolNotFoundError, subprocess.TimeoutExpired) as e:
            raise RuntimeError(str(e)) from e
        for m in res.get("matches", []):
            if m.get("id") == "UNKNOWN":
                r.add("Dateityp", "PRONOM (Siegfried)", "nicht erkannt", note=m.get("warning", ""))
                continue
            label = f"{m.get('id')} – {m.get('format')}" + (f" {m['version']}" if m.get("version") else "")
            r.add("Dateityp", "PRONOM (Siegfried)", label, key=m.get("id", ""), note=m.get("basis", ""))
            if m.get("warning"):
                r.add("Dateityp", "Siegfried-Hinweis", m["warning"])
        return r
