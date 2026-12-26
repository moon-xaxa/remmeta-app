"""Audio bereinigen (PLAN.md Abschnitt 5.3, M3a): MP3, AAC (ADTS), WAV, FLAC, Ogg Vorbis/Opus – in reinem Python.
M4A läuft über ``mp4.py`` (MP4-Container, wie Video).

Grund: ffmpeg wird von Smart App Control blockiert (PLAN.md Abschnitt 11 Punkt 14, Idee 1). Diese Formate sind
einfach aufgebaut; die Metadaten liegen in eigenen Blöcken, die sich herausschneiden lassen, ohne den Ton anzufassen.
Je Format baut ein eigenes Modul die Datei aus erlaubten Teilen neu (``mpegaudio``, ``riffchunks``, ``flacblocks``,
``oggpages``). Nicht mutagen (GPL).

Prüfung danach (sauber, aber kaputt ist auch ein Fehler):
1. Die Tondaten der Kopie sind Byte für Byte die des Originals (MP3/AAC: alle Frames; WAV: fmt und data; FLAC:
   alle Frames; Ogg: Kennungs- und Setup-Kopf und alle Audio-Seiten bis auf die Seitennummer).
2. Ein zweiter Durchlauf über die Kopie findet nichts mehr zu entfernen.
3. Wenn ffprobe startet: gleiche Zahl an Tonspuren mit gleichem Codec, Abtastrate und Kanälen. Ist ffprobe gesperrt
   oder fehlt es, entfällt nur dieser Teil.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

from ..core import progress, tools
from ..core.detect import FileKind
from . import flacblocks, mpegaudio, oggpages, riffchunks
from .base import CleanError, HandlerResult, Options

_ERRORS = (mpegaudio.MpegError, flacblocks.FlacError, riffchunks.WavError, oggpages.OggError)


def _format(kind: str, data: bytes) -> str:
    """Tatsächliches Format; „mp3“ heißt bei der Erkennung nur „beginnt mit ID3“."""
    if kind == "mp3":
        if mpegaudio.flac_after_id3(data) >= 0:
            return "flac"
        if mpegaudio.adts_after_id3(data):
            return "aac"
    return kind


def _rebuild(fmt: str, data: bytes) -> tuple[bytes, list[str], list[str]]:
    if fmt in ("mp3", "aac"):
        return *mpegaudio.rebuild(data, fmt), []
    if fmt == "flac":
        return flacblocks.rebuild(data)
    if fmt == "wav":
        return riffchunks.rebuild(data)
    return *oggpages.rebuild(data), []


def _payload(fmt: str, data: bytes) -> str:
    """Prüfsumme über die reinen Tondaten."""
    h = hashlib.sha256()
    if fmt in ("mp3", "aac"):
        for s, e in mpegaudio.scan(data, fmt)[0]:
            h.update(data[s:e])
    elif fmt == "flac":
        h.update(flacblocks.frames(data))
    elif fmt == "wav":
        for part in riffchunks.payload(data):
            h.update(len(part).to_bytes(8, "little") + part)
    else:
        for codec, heads, pages in oggpages.signature(data):
            h.update(codec.encode())
            for x in heads + pages:
                h.update(len(x).to_bytes(8, "little") + x)
    return h.hexdigest()


def probe(path: Path) -> list[tuple] | None:
    """Tonspuren laut ffprobe: [(Codec, Abtastrate, Kanäle)]; None, wenn ffprobe nicht läuft."""
    try:
        proc = tools.run("ffprobe", ["-v", "error", "-print_format", "json", "-show_streams", path.absolute()],
                         timeout=120)
        streams = json.loads(proc.stdout.decode("utf-8", "replace") or "{}").get("streams")
    except (OSError, tools.ToolNotFoundError, subprocess.TimeoutExpired, ValueError):
        return None
    if streams is None:
        return None
    return [(s.get("codec_name"), s.get("sample_rate"), s.get("channels")) for s in streams
            if s.get("codec_type") == "audio" and not s.get("disposition", {}).get("attached_pic")]


class AudioHandler:
    name = "Audio"
    kinds = frozenset({"mp3", "aac", "flac", "wav", "ogg"})

    def can_handle(self, kind: FileKind) -> bool:
        return kind.kind in self.kinds

    def clean(self, src: Path, dst: Path, opts: Options, *, kind: FileKind) -> HandlerResult:
        original = src.read_bytes()
        fmt = _format(kind.kind, original)
        progress.expect(5 * len(original))  # umbauen, zweimal Prüfsumme, zweiter Durchlauf, Kopie ablegen
        try:
            cleaned, removed, notes = _rebuild(fmt, original)
        except _ERRORS as e:
            raise CleanError(_sentence(str(e))) from e
        progress.advance(len(original))
        dst.write_bytes(cleaned)
        res = HandlerResult(removed=removed, warnings=list(notes))
        self._verify(fmt, original, cleaned, src, dst)
        return res

    @staticmethod
    def _verify(fmt: str, original: bytes, cleaned: bytes, src: Path, dst: Path) -> None:
        try:
            want = _payload(fmt, original)
            progress.advance(len(original))
            same = want == _payload(fmt, cleaned)
            progress.advance(len(original))
            again, left, _ = _rebuild(fmt, cleaned)
            progress.advance(len(original))
        except _ERRORS as e:
            raise CleanError(f"Bereinigte Kopie ließ sich nicht prüfen ({e}) – abgebrochen.") from e
        if not same:
            raise CleanError("Die Tondaten der Kopie weichen vom Original ab – abgebrochen.")
        if again != cleaned or left:
            raise CleanError("Die Kopie ist nicht vollständig bereinigt (zweiter Durchlauf fand noch etwas: "
                             + ("; ".join(left) or "anderer Aufbau") + ") – abgebrochen.")
        before = probe(src)
        if not before:  # ffprobe gesperrt, oder es erkennt schon das Original nicht (z. B. falsche Endung)
            return
        after = probe(dst)
        if after is None or after != before:
            raise CleanError(f"ffprobe sieht in der Kopie andere Tonspuren ({after}) als im Original ({before}) "
                             "– abgebrochen.")


def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:]
