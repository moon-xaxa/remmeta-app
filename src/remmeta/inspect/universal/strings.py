"""Lesbare Texte in den Rohdaten, gefiltert auf Verräterisches: Pfade, URLs, E-Mails, GUIDs, Software."""

from __future__ import annotations

import bisect
import re

from ...core import progress
from ..base import Context, FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from .fsinfo import human_size

GROUP = "Lesbare Texte"
MAX_PER_CATEGORY = 40
COST = 12  # so viel länger als eine Prüfsumme dauert die Suche je Byte (für den Fortschritt)

_PATH_CHARS = rb"[^\x00-\x1f\"<>|*?\\/:]"
CATEGORIES: list[tuple[str, re.Pattern[bytes], str, str]] = [
    ("Windows-Pfad mit Benutzername",
     # auch mit verdoppelten Backslashes, wie in JSON, STEP oder Quelltext („C:\\\\Users\\\\…“)
     re.compile(rb"[A-Za-z]:\\{1,2}(?:Users|Benutzer|Dokumente und Einstellungen|Documents and Settings)\\{1,2}"
                + _PATH_CHARS + rb"{1,64}(?:\\{1,2}" + _PATH_CHARS + rb"{1,128}){0,12}", re.I),
     RISK_WARN, "Pfad mit Benutzername gefunden"),
    ("macOS/Linux-Pfad mit Benutzername",
     re.compile(rb"/(?:Users|home)/[A-Za-z0-9._ -]{1,64}(?:/[^\x00-\x1f\"<>|:]{1,128}){0,12}"),
     RISK_WARN, "Pfad mit Benutzername gefunden"),
    ("Netzwerkpfad (Rechnername)",
     # nicht mitten in einem Pfad mit verdoppelten Backslashes („C:\\\\Users\\\\name“)
     # Rechnername ab 2 Zeichen, Freigabename aus üblichen Zeichen (sonst Zufallstreffer in komprimierten Daten)
     re.compile(rb"(?<![A-Za-z0-9_.:\\-])\\\\[A-Za-z0-9][A-Za-z0-9._-]{1,62}\\[A-Za-z0-9$_][A-Za-z0-9$._ -]{0,79}"
                rb"(?:\\" + _PATH_CHARS + rb"{1,128}){0,12}"),
     RISK_WARN, "Netzwerkpfad mit Rechnernamen gefunden"),
    ("Andere Windows-Pfade",
     re.compile(rb"(?<![A-Za-z])[A-Za-z]:\\" + _PATH_CHARS + rb"{1,128}(?:\\" + _PATH_CHARS + rb"{1,128}){0,12}"),
     RISK_INFO, ""),
    ("E-Mail-Adresse",
     re.compile(rb"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})*\.[A-Za-z]{2,24}"),
     RISK_WARN, "E-Mail-Adresse gefunden"),
    ("Internetadresse (URL)", re.compile(rb"(?:https?|ftp|file|smb)://[^\s\x00-\x1f\"'<>\\]{3,300}", re.I),
     RISK_INFO, ""),
    ("GUID/UUID", re.compile(rb"\{?[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\}?"),
     RISK_INFO, ""),
    ("Software/Gerät",
     re.compile(rb"(?<![A-Za-z])(?:Adobe (?:Photoshop|Lightroom|Illustrator|InDesign|Acrobat|Premiere|After Effects|"
                rb"Firefly|XMP Core|Bridge)[^\x00-\x1f\"<>]{0,30}|GIMP[ 0-9.]{0,10}|Inkscape[ 0-9.]{0,10}|"
                rb"Microsoft(?:\xae)? (?:Office|Word|Excel|PowerPoint|Windows)[^\x00-\x1f\"<>]{0,24}|"
                rb"LibreOffice[^\x00-\x1f\"<>]{0,24}|OpenOffice[^\x00-\x1f\"<>]{0,24}|iPhone [0-9A-Za-z ]{1,20}|"
                rb"iPad[0-9A-Za-z ,]{0,20}|Pixel [0-9][0-9A-Za-z ]{0,12}|SM-[A-Z][0-9]{3,4}[A-Z]?|"
                rb"Canon EOS[^\x00-\x1f\"<>]{0,24}|NIKON [A-Z0-9 ]{1,20}|ILCE-[0-9A-Z]{2,6}|GoPro[^\x00-\x1f]{0,20}|"
                rb"DJI [A-Za-z0-9 ]{1,20}|Snapseed|Picasa|ImageMagick[ 0-9.]{0,10}|Paint\.NET[ 0-9.]{0,10}|"
                rb"Affinity (?:Photo|Designer|Publisher)[ 0-9.]{0,10}|HandBrake[ 0-9.]{0,10}|Lavf[0-9.]{2,12}|"
                rb"Lavc[0-9.]{2,12}|pdfTeX[^\x00-\x1f]{0,20}|Quartz PDFContext|Skia/PDF[^\x00-\x1f]{0,10}|"
                rb"Midjourney|DALL-E|Stable Diffusion|ComfyUI|Canva|WhatsApp|Telegram|Signal|Snapchat|"
                rb"Instagram|Google Photos|Samsung [A-Z][a-z]+|Android [0-9.]{1,6}|Windows Photo Editor|"
                rb"Apple (?:Mobile|Photos|Preview|Pages|Keynote|Numbers)[^\x00-\x1f\"<>]{0,10})"),
     RISK_INFO, ""),
]
# Namensraum-Adressen in XML/XMP sind Technik, keine Herkunft
_NOISE_URL = re.compile(r"//(?:ns\.adobe\.com|www\.w3\.org|purl\.org|schemas\.openxmlformats\.org|schemas\.microsoft"
                        r"\.com|iptc\.org|cipa\.jp|ns\.google\.com|xmlns\.com|openoffice\.org|www\.idpf\.org|"
                        r"docs\.oasis-open\.org|ns\.apple\.com|www\.apple\.com/DTDs|ns\.microsoft\.com|"
                        r"ns\.useplus\.org|www\.aiim\.org|www\.npes\.org|creativecommons\.org/ns|"
                        r"c2pa\.org|www\.color\.org|schema\.org)", re.I)
# Passwort in „schema://benutzer:passwort@host“: nie als E-Mail-Adresse oder im Klartext zeigen
_CRED_BEFORE = re.compile(rb"://[^/\s:@\x00]{0,64}:$")
_URL_CRED = re.compile(r"(://[^/\s:@]{1,64}:)[^@\s/]{1,128}@")
# Schlüssel in Adressen (Tracker-Passkey, API-Token): nur den Anfang zeigen
_URL_KEY = re.compile(r"((?:passkey|authkey|torrent_pass|apikey|api_key|access_token|token)=[A-Za-z0-9_-]{4})"
                      r"[A-Za-z0-9_-]{4,}", re.I)
_PATH_KEY = re.compile(r"((?:/announce(?:\.php)?)?/[A-Fa-f0-9]{4})[A-Fa-f0-9]{12,60}(?=/announce|$|[/?])")  # Tracker
_BENCODE_TAIL = re.compile(r"\d{1,4}:[A-Za-z][\w .-]*.*$")  # „…/announce8:comment…“ in Torrent-Dateien
_UTF16 = re.compile(rb"(?:[\x20-\x7e]\x00){6,}")
_RUNS = re.compile(rb"[\x20-\x7e\t]{5,}")


class _Text:
    """Lesbare Abschnitte einer Datei, mit Nullbytes verbunden, plus Rückrechnung auf Datei-Offsets."""

    def __init__(self) -> None:
        self.parts: list[bytes | bytearray] = []
        self.starts: list[int] = []  # Position im verbundenen Text
        self.offsets: list[int] = []  # Offset in der Datei
        self._pos = 0

    def add(self, data: bytes, offset: int) -> None:
        self.parts.append(data)
        self.starts.append(self._pos)
        self.offsets.append(offset)
        self._pos += len(data) + 1

    def extend_last(self, data: bytes) -> None:
        last = self.parts[-1]
        if not isinstance(last, bytearray):
            last = self.parts[-1] = bytearray(last)
        last += data
        self._pos += len(data)

    def joined(self) -> bytes:
        return b"\x00".join(self.parts)

    def file_offset(self, pos: int) -> int:
        i = bisect.bisect_right(self.starts, pos) - 1
        return self.offsets[i] + (pos - self.starts[i]) if i >= 0 else pos


def readable_text(chunk, base: int) -> _Text:
    """ASCII-Abschnitte (ab 5 Zeichen); getrennt nur durch ein UTF-8-Zeichen (z. B. Umlaut) → zusammengefügt."""
    t = _Text()
    prev_end = -10
    for m in _RUNS.finditer(chunk):
        s, e = m.span()
        gap = s - prev_end
        if t.parts and 2 <= gap <= 4:
            between = bytes(chunk[prev_end:s])
            try:
                between.decode("utf-8")
                if between[0] >= 0xC2:
                    t.extend_last(between + m.group())
                    prev_end = e
                    continue
            except UnicodeDecodeError:
                pass
        t.add(m.group(), base + s)
        prev_end = e
    return t


def _plausible(category: str, s: str) -> bool:
    """Filtert Zufallstreffer aus Binärdaten: Pfade brauchen sinnvolle Namen aus überwiegend normalen Zeichen."""
    if not s.isprintable():
        return False
    if category == "E-Mail-Adresse" and s.lower().endswith("@openssh.com"):
        return False  # Schlüsseltypen wie „ssh-ed25519-cert-v01@openssh.com“, keine Adresse
    if "Pfad" in category:
        body = s[3:] if category == "Andere Windows-Pfade" else s
        parts = [x for x in body.replace("/", "\\").split("\\") if x]
        if not parts or max(len(x) for x in parts) < 3:
            return False
        normal = sum(c.isalnum() or c in " ._-()" for c in body)
        if normal / max(1, len(body)) < 0.85:
            return False
        if category == "Andere Windows-Pfade" and len(body) < 6:
            return False
    return True


def _regions(f: FileInput, budget: int) -> list[tuple[int, int]]:
    if f.size <= budget:
        return [(0, f.size)]
    head = budget * 3 // 4
    return [(0, head), (f.size - (budget - head), f.size)]


class Strings:
    name = "Lesbare Texte"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.size > 0

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        data = f.data
        hits: dict[str, dict[str, int]] = {name: {} for name, *_ in CATEGORIES}
        noise = 0
        regions = _regions(f, ctx.options.limits.max_strings_bytes)
        views: list[_Text] = []
        # Fortschritt: je Bereich zwei Durchgänge (ASCII, UTF-16), dann jede Kategorie in jedem der beiden Texte
        step = COST * sum(e - s for s, e in regions) // (2 * len(regions) * (1 + len(CATEGORIES))) if f.is_top else 0
        for start, end in regions:
            chunk = data[start:end]
            views.append(readable_text(chunk, start))
            progress.advance(step)
            # UTF-16LE-Texte (Windows-Programme, Office-Binärformate) zusätzlich als ASCII prüfen
            wide = _Text()
            for m in _UTF16.finditer(chunk):
                wide.add(m.group().replace(b"\x00", b""), start + m.start())
            views.append(wide)
            progress.advance(step)
        user_paths: set[str] = set()
        for view in views:
            chunk = view.joined()
            for name, pat, _risk, _warn in CATEGORIES:
                bucket = hits[name]
                for m in pat.finditer(chunk):
                    try:
                        s = m.group().decode("utf-8").rstrip(".,;)")
                    except UnicodeDecodeError:
                        continue  # Zufallstreffer in komprimierten Daten
                    if not _plausible(name, s):
                        continue
                    if name == "E-Mail-Adresse" and _CRED_BEFORE.search(chunk, max(0, m.start() - 80), m.start()):
                        continue  # Passwort einer Zugangsadresse (meldet die Quellcode-Analyse gekürzt)
                    if name == "Internetadresse (URL)":
                        if f.kind.kind == "torrent":
                            # bencode: „33:http://…“ – die Länge davor sagt, wo die Adresse endet
                            lm = re.search(rb"(\d{1,4}):$", chunk[max(0, m.start() - 5):m.start()])
                            s = s[:int(lm.group(1))] if lm else _BENCODE_TAIL.sub("", s)
                            s = _PATH_KEY.sub(r"\1…", s)
                        s = _URL_KEY.sub(r"\1…", _URL_CRED.sub(r"\1•••@", s))
                    if name == "Internetadresse (URL)" and _NOISE_URL.search(s):
                        noise += 1
                        continue
                    if name == "Andere Windows-Pfade" and s in user_paths:
                        continue
                    if name.endswith("mit Benutzername"):
                        user_paths.add(s)
                    if s not in bucket:
                        if len(bucket) >= MAX_PER_CATEGORY:
                            bucket.setdefault("…", 0)
                            bucket["…"] += 1
                            continue
                        bucket[s] = view.file_offset(m.start())
                progress.advance(step)
        # „Andere Windows-Pfade“ ohne die schon als Benutzerpfad gemeldeten
        others = hits["Andere Windows-Pfade"]
        for p in list(others):
            if any(u.startswith(p) or p.startswith(u) for u in user_paths):
                del others[p]
        for name, _pat, risk, warning in CATEGORIES:
            bucket = hits[name]
            more = bucket.pop("…", 0)
            for s, off in bucket.items():
                r.add(GROUP, name, s, key=f"0x{off:X}", risk=risk)
            if more:
                r.add(GROUP, name, f"… und {more} weitere", risk=risk)
            if bucket and warning:
                r.warnings.append(f"{warning} ({len(bucket)}×)")
        if noise:
            r.add(GROUP, "Namensraum-Adressen (Technik)", f"{noise} ausgeblendet")
        if len(regions) > 1:
            r.add(GROUP, "Hinweis", f"Große Datei: nur Anfang und Ende durchsucht "
                                    f"({human_size(ctx.options.limits.max_strings_bytes)})")
        return r
