"""Google-Fotos-Export (Takeout) lesen: zu jedem Foto liegt eine JSON-Datei mit Aufnahmezeit, Ort und Beschreibung.

Google schreibt die Angaben beim Export nicht in die Fotos zurück. Die Namen der JSON-Dateien folgen Regeln mit Tücken:
gekürzt auf 46 Zeichen, „(1)“ an anderer Stelle, eine gemeinsame Datei für bearbeitete Fassung und Live-Foto-Video.
Namen von Personen in der JSON-Datei werden nicht übernommen.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..core.backup import original_of

MAX_JSON = 4 * 1024 * 1024
LIMIT = 46  # Zeichen vor „.json“, danach kürzt Google
_EXTRA = "supplemental-metadata"
_NUM = re.compile(r"\((\d+)\)$")
_EDITED = re.compile(r"-(?:edited|bearbeitet|effects|collage|animation|modifié|modificato|editado|bewerkt|edytowane|редактировано|編集済み)$",
                     re.I)
MEDIA = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif", ".avif", ".jxl", ".tif", ".tiff", ".bmp", ".mp4", ".mov",
         ".m4v", ".3gp", ".mkv", ".webm", ".avi", ".mpg", ".mts", ".wmv", ".mp", ".dng", ".cr2", ".cr3", ".nef", ".arw", ".raf",
         ".orf", ".rw2", ".srw", ".pef"}


@dataclass(frozen=True)
class Sidecar:
    path: Path
    title: str = ""
    taken: int | None = None  # Sekunden seit 1970 (UTC)
    place: tuple[float, float, float | None] | None = None
    description: str = ""


@dataclass
class Scan:
    pairs: list[tuple[Path, Sidecar]] = field(default_factory=list)
    without: list[Path] = field(default_factory=list)  # Fotos/Videos ohne passende JSON-Datei
    unused: int = 0  # JSON-Dateien ohne Foto


def _place(raw: dict) -> tuple[float, float, float | None] | None:
    for key in ("geoData", "geoDataExif"):
        g = raw.get(key)
        try:
            lat, lon, alt = float(g["latitude"]), float(g["longitude"]), float(g.get("altitude") or 0)
        except (TypeError, KeyError, ValueError):
            continue
        if (lat or lon) and abs(lat) <= 90 and abs(lon) <= 180:  # 0/0 = unbekannt
            return lat, lon, alt or None
    return None


def read(path: Path) -> Sidecar | None:
    """None, wenn die JSON-Datei nicht zu einem Foto gehört (Album-Angaben, fremdes JSON)."""
    try:
        if path.stat().st_size > MAX_JSON:
            return None
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("photoTakenTime"), dict):
        return None
    try:
        taken = int(raw["photoTakenTime"]["timestamp"])
        taken = taken if -5_000_000_000 < taken < 5_000_000_000 and taken else None
    except (KeyError, TypeError, ValueError):
        taken = None
    text = lambda k: raw[k].strip() if isinstance(raw.get(k), str) else ""  # noqa: E731
    return Sidecar(path, text("title"), taken, _place(raw), text("description"))


def json_base(name: str) -> tuple[str, str, bool]:
    """(Name des Fotos laut JSON-Dateiname, Nummer, gekürzt?). ``a.jpg.supplemental-metadata(1).json`` → („a.jpg“, „1“)."""
    stem = name[:-5]
    num = ""
    if m := _NUM.search(stem):
        num, stem = m[1], stem[: m.start()]
    cut = len(stem) >= LIMIT - 1
    head, dot, tail = stem.rpartition(".")
    if dot and _EXTRA.startswith(tail.lower()) and "." in head + ("." if cut else ""):
        stem, cut = head, cut and "." not in head  # der Name des Fotos steht vollständig davor
    return stem, num, cut


def media_key(name: str) -> tuple[str, str, str]:
    """(Name ohne Nummer, Nummer, Endung). Google schreibt die Nummer vor die Endung: ``a(1).jpg``."""
    p = Path(name)
    stem, num = p.stem, ""
    if m := _NUM.search(stem):
        num, stem = m[1], stem[: m.start()]
    return stem, num, p.suffix


def match(media: list[Path], sidecars: dict[Path, Sidecar]) -> tuple[list[tuple[Path, Sidecar]], list[Path]]:
    """Fotos eines Ordners ihren JSON-Dateien zuordnen."""
    exact: dict[tuple[str, str], Sidecar] = {}
    by_stem: dict[tuple[str, str], list[Sidecar]] = {}
    cut: list[tuple[str, str, Sidecar]] = []
    for path, s in sidecars.items():
        base, num, short = json_base(path.name)
        exact.setdefault((base.lower(), num), s)
        by_stem.setdefault((Path(base).stem.lower(), num), []).append(s)
        if short:
            cut.append((base.lower(), num, s))

    def find(stem: str, num: str, ext: str) -> Sidecar | None:
        name = (stem + ext).lower()
        if s := exact.get((name, num)):
            return s
        hits = [s for base, n, s in cut if n == num and name.startswith(base)]
        if len(hits) == 1:
            return hits[0]
        if (hits := by_stem.get((stem.lower(), num), [])) and len(hits) == 1:
            return hits[0]  # Live Photo: IMG_1.MP4 gehört zu IMG_1.HEIC.json
        return exact.get((stem.lower(), num))  # JSON ohne Endung im Namen

    pairs, without = [], []
    for p in media:
        stem, num, ext = media_key(p.name)
        s = find(stem, num, ext)
        if s is None and (m := _EDITED.search(stem)):
            s = find(stem[: m.start()], num, ext)
        if s is None and num:  # „(1)“ gehört zum Namen selbst
            s = find(f"{stem}({num})", "", ext)
        if s:
            pairs.append((p, s))
        else:
            without.append(p)
    return pairs, without


def scan(folder: str | Path) -> Scan:
    """Ordner (mit Unterordnern) durchsuchen. Liest nur die JSON-Dateien."""
    out = Scan()
    by_dir: dict[Path, tuple[list[Path], dict[Path, Sidecar]]] = {}
    for p in sorted(x for x in Path(folder).rglob("*") if x.is_file()):
        media, sides = by_dir.setdefault(p.parent, ([], {}))
        if p.suffix.lower() == ".json":
            if s := read(p):
                sides[p] = s
        elif p.suffix.lower() in MEDIA and original_of(p) is None:  # Sicherungen aus einem früheren Lauf gehören nicht dazu
            media.append(p)
    for media, sides in by_dir.values():
        pairs, without = match(media, sides)
        out.pairs += pairs
        out.without += without
        used = {s.path for _, s in pairs}
        out.unused += sum(1 for p in sides if p not in used)
    return out
