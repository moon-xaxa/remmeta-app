"""Unsichtbare Zeichen in Text finden und entfernen (Bereinigen von Textdateien, Anzeige in „Anzeigen“).

Solche Zeichen sieht man beim Lesen nicht. Sie bleiben beim Kopieren erhalten und werden benutzt, um Texte zu
markieren (Wasserzeichen, wer hat welche Fassung bekommen) oder um Text zu verstecken. Entfernt wird nur, was an seiner
Stelle keine Wirkung auf die Darstellung hat; nötige Zeichen bleiben: Verbinder in Emojis und in arabischer oder
indischer Schrift, Varianten-Zeichen hinter Emojis und Schriftzeichen, Flaggen, Schreibrichtung in Texten mit Hebräisch
oder Arabisch.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

_VS = "\ufe00-\ufe0f\U000e0100-\U000e01ef"
_BIDI = "\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069"
_TAGS = "\U000e0000-\U000e007f"
# Nullbreite-Zeichen, unsichtbare Rechenzeichen, veraltete Formatzeichen, Anmerkungs-Marken
_ZERO = "\u200b-\u200d\u2060-\u2065\ufeff\u180e\u034f\u206a-\u206f\ufff9-\ufffb"
_FLAG = "\U0001f3f4[\U000e0030-\U000e0039\U000e0061-\U000e007a]{3,6}\U000e007f"  # Flaggen wie Schottland, Wales
_CANDIDATE = re.compile(f"(?P<flag>{_FLAG})|(?P<zero>[{_ZERO}])|(?P<shy>\u00ad)|(?P<bidi>[{_BIDI}])|(?P<vs>[{_VS}]+)|"
                        f"(?P<tag>[{_TAGS}]+)")
_RTL = re.compile("[\u0590-\u08ff\ufb1d-\ufdff\ufe70-\ufefc\U00010800-\U00010fff\U0001e800-\U0001efff]")
# Schriften, in denen ZWJ/ZWNJ die Form der Buchstaben steuern (Arabisch, Syrisch, indische und südostasiatische, Mongolisch)
_JOINING = re.compile("[\u0600-\u109f\u1780-\u18af\u1900-\u1cff\ua800-\uabff\ufb50-\ufdff\ufe70-\ufefc\U00010a00-\U00011fff]")
_RARE_SPACE = re.compile("[\u2000-\u200a\u202f\u205f]")
# Dasselbe als \uXXXX in JSON; eine gerade Zahl Backslashes davor ist Text, kein Zeichen
_JSON_ESCAPE = re.compile(r"(?<!\\)((?:\\\\)*)\\u(?:200b|2060|206[1-4a-f]|feff|00ad|180e|034f|fff[9ab]|"
                          r"db40\\udc[0-7][0-9a-f])", re.I)

ZERO, SHY, BIDI, VARIANT, TAG = ("Nullbreite-Zeichen", "Weiche Trennstriche", "Steuerzeichen für die Schreibrichtung",
                                 "Unsichtbare Varianten-Zeichen", "Unsichtbare Tag-Zeichen")


@dataclass
class Found:
    counts: Counter = field(default_factory=Counter)  # Art → Anzahl
    messages: list[str] = field(default_factory=list)  # Text, der in unsichtbaren Zeichen steckte
    rare_spaces: int = 0  # ungewöhnliche Leerzeichen (bleiben, sie sind sichtbar)
    direction_kept: int = 0  # Schreibrichtungs-Zeichen, die wegen Hebräisch/Arabisch bleiben

    @property
    def total(self) -> int:
        return sum(self.counts.values())


def _emoji(ch: str) -> bool:
    return bool(ch) and (unicodedata.category(ch) == "So" or "\U0001f000" <= ch <= "\U0001faff")


def _joins(text: str, pos: int) -> bool:
    """ZWJ/ZWNJ an ``pos`` wird gebraucht (Emoji-Folge oder verbundene Schrift)."""
    i = pos - 1
    while i >= 0 and (text[i] in "\ufe0e\ufe0f" or "\U0001f3fb" <= text[i] <= "\U0001f3ff"):
        i -= 1
    before, after = text[i] if i >= 0 else "", text[pos + 1] if pos + 1 < len(text) else ""
    if before and _JOINING.match(before):
        return True
    return text[pos] == "\u200d" and _emoji(before) and _emoji(after)


def _variant_ok(text: str, pos: int, vs: str) -> bool:
    """Ein einzelnes Varianten-Zeichen hinter einem Zeichen, das Varianten hat."""
    if pos == 0:
        return False
    base = text[pos - 1]
    cat = unicodedata.category(base)
    if vs in "\ufe0e\ufe0f":
        if base in "0123456789#*":
            return text[pos + 1:pos + 2] == "\u20e3"  # Tasten-Emoji
        return cat in ("So", "Sm", "Sk") or base in "\u203c\u2049\u2139\u3030"
    return cat in ("Lo", "Sm") or (base == "0" and vs == "\ufe00")


def _vs_message(run: str) -> str:
    """Bytes, die als Folge von Varianten-Zeichen an ein Zeichen gehängt wurden."""
    data = bytes(o - 0xFE00 if (o := ord(c)) < 0xFE10 else o - 0xE0100 + 16 for c in run)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return ""
    return text if len(text) > 2 and text.isprintable() else ""


def strip(text: str, *, json: bool = False) -> tuple[str, Found]:
    """Text ohne unsichtbare Zeichen und was gefunden wurde. ``json``: auch als ``\\u200b`` geschriebene."""
    found = Found(rare_spaces=len(_RARE_SPACE.findall(text)))
    rtl: bool | None = None

    def repl(m: re.Match[str]) -> str:
        nonlocal rtl
        kind, s = m.lastgroup, m.group()
        if kind == "flag":
            return s
        if kind == "zero":
            if s in "\u200c\u200d" and _joins(text, m.start()):
                return s
            if s == "\u180e" and m.start() and "\u1800" <= text[m.start() - 1] <= "\u18af":
                return s  # Mongolisch
            if s == "\ufeff" and m.start() == 0:
                return s  # Kodierungs-Kennung am Dateianfang
            found.counts[ZERO] += 1
        elif kind == "shy":
            found.counts[SHY] += 1
        elif kind == "bidi":
            if rtl is None:
                rtl = bool(_RTL.search(text))
            if rtl:
                found.direction_kept += 1
                return s
            found.counts[BIDI] += 1
        elif kind == "vs":
            keep = s[0] if _variant_ok(text, m.start(), s[0]) else ""
            if len(s) > len(keep):
                found.counts[VARIANT] += len(s) - len(keep)
                if msg := _vs_message(s[len(keep):]) or _vs_message(s):
                    found.messages.append(msg)
            return keep
        else:
            found.counts[TAG] += len(s)
            if msg := "".join(chr(ord(c) - 0xE0000) for c in s if "\U000e0020" <= c <= "\U000e007e").strip():
                found.messages.append(msg)
        return ""

    out = _CANDIDATE.sub(repl, text)
    if json:
        def unescape(m: re.Match[str]) -> str:
            found.counts[SHY if m.group().lower().endswith("00ad") else TAG if "db40" in m.group().lower() else ZERO] += 1
            return m.group(1)

        while (new := _JSON_ESCAPE.sub(unescape, out)) != out:  # mehrere hintereinander
            out = new
    return out, found
