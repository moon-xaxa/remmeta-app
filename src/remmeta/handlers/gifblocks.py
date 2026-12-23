"""GIF aus erlaubten Blöcken neu zusammensetzen (Grundsatz 2).

Bleiben: Kopf, Farbtabellen, Bilder, Steuerblöcke für Animation (Graphic Control, ``NETSCAPE2.0``/``ANIMEXTS1.0``)
und das ICC-Profil (``ICCRGBG1``, wird wie überall entschärft).
Weg: Kommentare, XMP und alle anderen Anwendungsblöcke sowie alles nach dem Abschluss-Byte, außerdem
Klartext-Blöcke samt ihrem Steuerblock davor (TB1b): Die Norm sieht vor, den Text ins Bild zu zeichnen, aber
praktisch kein Programm tut das – der Text ist also unsichtbar und kann beliebiges enthalten. Die Pixel ändern sich
dadurch in keinem gängigen Programm. Ein fehlendes Abschluss-Byte wird ergänzt (``feed``).
"""

from __future__ import annotations

_KEEP_APP = (b"NETSCAPE2.0", b"ANIMEXTS1.0", b"ICCRGBG1012")


class GifError(ValueError):
    pass


def _subblocks(data: bytes, pos: int) -> int:
    """Offset direkt nach der Folge von Unterblöcken ab ``pos`` (inkl. Null-Block)."""
    n = len(data)
    while True:
        if pos >= n:
            raise GifError("Datei abgeschnitten")
        size = data[pos]
        pos += 1 + size
        if size == 0:
            return pos


def scan(data: bytes) -> tuple[int, list[tuple[str, int, int]], int, bool]:
    """(Ende von Kopf + globaler Farbtabelle, [(Art, Start, Ende)], Ende der Bilddaten, Abschluss vorhanden)."""
    if data[:6] not in (b"GIF87a", b"GIF89a") or len(data) < 13:
        raise GifError("keine GIF-Datei")
    packed = data[10]
    gct_end = pos = 13 + (3 * 2 ** ((packed & 7) + 1) if packed & 0x80 else 0)
    blocks: list[tuple[str, int, int]] = []
    n = len(data)
    while True:
        if pos >= n:
            if not any(k == "image" for k, _, _ in blocks):
                raise GifError("keine Bilddaten")
            return gct_end, blocks, pos, False  # fehlender Abschluss: häufig, wird ergänzt
        b = data[pos]
        if b == 0x3B:
            return gct_end, blocks, pos + 1, True
        if b == 0x2C:
            if pos + 10 > n:
                raise GifError("Bildkopf abgeschnitten")
            lpacked = data[pos + 9]
            p = pos + 10 + (3 * 2 ** ((lpacked & 7) + 1) if lpacked & 0x80 else 0)
            end = _subblocks(data, p + 1)  # +1: LZW-Startcodegröße
            blocks.append(("image", pos, end))
        elif b == 0x21:
            if pos + 2 > n:
                raise GifError("Erweiterung abgeschnitten")
            label = data[pos + 1]
            end = _subblocks(data, pos + 2)
            if label == 0xFF:
                ident = data[pos + 3:pos + 14] if pos + 3 < n and data[pos + 2] == 11 else b""
                blocks.append(("app:" + ident.decode("latin-1", "replace"), pos, end))
            else:
                blocks.append(({0xF9: "gce", 0xFE: "comment", 0x01: "text"}.get(label, f"ext:{label:02X}"), pos, end))
        else:
            raise GifError(f"unerwartetes Byte 0x{b:02X} bei Offset {pos}")
        pos = end


def _label(kind: str) -> str:
    if kind == "comment":
        return "Kommentar"
    if kind == "text":
        return "Klartext-Block (unsichtbarer Text)"
    if kind.startswith("app:"):
        ident = kind[4:]
        return "XMP (Anwendungsblock)" if ident.startswith("XMP Data") else f"Anwendungsblock „{ident}“"
    return f"Erweiterung {kind[4:]}"


def _keep(kind: str) -> bool:
    if kind.startswith("app:"):
        return kind[4:].encode("latin-1") in _KEEP_APP
    return kind in ("image", "gce")


def _blocks_at(data: bytes, pos: int) -> list[bytes]:
    out = []
    while data[pos]:
        out.append(data[pos + 1:pos + 1 + data[pos]])
        pos += 1 + data[pos]
    return out


def _tidy(kind: str, block: bytes) -> tuple[bytes, bool]:
    """(Block nur mit den genormten Angaben, etwas entfernt?). In Steuerblöcken und den Animations-Angaben
    (Wiederholungen, Puffergröße) können weitere Unterblöcke mit beliebigen Daten stehen."""
    if kind == "gce":
        subs = _blocks_at(block, 2)
        if len(subs) > 1 or (subs and len(subs[0]) != 4):
            return block[:2] + b"\x04" + subs[0][:4].ljust(4, b"\0") + b"\0", True
    elif kind in ("app:NETSCAPE2.0", "app:ANIMEXTS1.0"):
        subs = _blocks_at(block, 14)
        keep = [s for s in subs if (s[:1], len(s)) in ((b"\x01", 3), (b"\x02", 5))][:2]
        if keep != subs:
            return (block[:14] + b"".join(bytes((len(s),)) + s for s in keep) + b"\0") if keep else b"", True
    return block, False


def rebuild(data: bytes) -> tuple[bytes, list[str]]:
    gct_end, blocks, end, _closed = scan(data)
    out = bytearray(data[:gct_end])
    dropped: list[str] = []
    for i, (kind, start, bend) in enumerate(blocks):
        nxt = next((k for k, _, _ in blocks[i + 1:] if k in ("image", "text")), None)
        if kind == "gce" and nxt == "text":
            continue  # Steuerblock gehört zum (entfernten) Klartext, nicht zum nächsten Bild
        if _keep(kind):
            block, tidied = _tidy(kind, data[start:bend])
            out += block
            if tidied:
                dropped.append("Zusätzliche Daten in einem Steuerblock")
        else:
            dropped.append(_label(kind))
    out += b"\x3b"
    if end < len(data):
        dropped.append(f"Daten nach dem Bildende ({len(data) - end} Bytes)")
    return bytes(out), dropped


def describe(data: bytes) -> list[str]:
    try:
        _h, blocks, end, _c = scan(data)
    except GifError:
        return []
    labels = [_label(k) for k, _, _ in blocks if k not in ("image", "gce")
              and k not in ("app:NETSCAPE2.0", "app:ANIMEXTS1.0")]
    labels = [("ICC-Farbprofil" if lab == "Anwendungsblock „ICCRGBG1012“" else lab) for lab in labels]
    if end < len(data):
        labels.append(f"Daten nach dem Bildende ({len(data) - end} Bytes)")
    return labels


def feed(data: bytes) -> bytes:
    """Eingabe für ExifTool: angehängte Daten weg, fehlendes Abschluss-Byte ergänzt (ExifTool bricht sonst ab)."""
    _h, _b, end, closed = scan(data)
    return data[:end] if closed else data[:end] + b"\x3b"


def end(data: bytes) -> int:
    """Offset direkt nach dem regulären Dateiende (alles danach ist angehängt)."""
    return scan(data)[2]
