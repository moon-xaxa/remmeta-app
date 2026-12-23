"""TA6a: Funde aus der Gegenprobe „Anzeigen“ mit echten Mediendateien. Selbst gebaute Dateien mit ausgedachten
Werten; welche echten Dateien was gezeigt haben, steht in PLAN-ANZEIGE.md Abschnitt „Stand nach TA6a“."""

from __future__ import annotations

import io
import struct

from PIL import Image
from test_v6i import _vals

from remmeta.inspect import inspect_path
from remmeta.inspect.base import Options
from remmeta.inspect.model import RISK_WARN
from remmeta.inspect.special import icc
from remmeta.inspect.summary import summarize
from remmeta.inspect.universal import signatures, strings

O = Options(engines=False)


def _icc_display(serial: int, screen: bool = True) -> bytes:
    """Minimales Bildschirmprofil wie von macOS: Klasse „mntr“, Apple-Block „mmod“ und „ndin“."""
    mmod = b"mmod" + b"\x00" * 4 + struct.pack(">IIII", 0x0610, 0x1234, serial, 0) + b"\x00" * 16
    ndin = b"ndin" + b"\x00" * 8
    tags = [(b"mmod", mmod), (b"ndin", ndin)] if screen else [(b"desc", b"desc" + b"\x00" * 8)]
    off = 128 + 4 + 12 * len(tags)
    table, body = b"", b""
    for sig, data in tags:
        table += struct.pack(">4sII", sig, off + len(body), len(data))
        body += data
    size = off + len(body)
    head = struct.pack(">I", size) + b"appl" + b"\x02\x10\x00\x00" + b"mntr" + b"RGB XYZ " + b"\x00" * 12 + b"acsp"
    head = head.ljust(128, b"\x00")
    return head + struct.pack(">I", len(tags)) + table + body


def test_bildschirmprofil_mit_seriennummer(tmp_path):
    p = tmp_path / "bildschirmfoto.png"
    Image.new("RGB", (8, 8), "white").save(p, icc_profile=_icc_display(87654321))
    r = inspect_path(p, O)
    assert _vals(r, icc.GROUP, "Bildschirm-Hersteller") == ["APP (Apple)"]
    assert _vals(r, icc.GROUP, "Bildschirm-Modell") == ["0x1234"]
    assert _vals(r, icc.GROUP, "Bildschirm-Seriennummer") == ["87654321"]
    s = summarize(r)
    fact = next(f for f in s.facts if f.label.startswith("Bildschirm"))
    assert "Seriennummer 87654321" in fact.value and fact.risk == RISK_WARN
    # Standardprofil ohne mmod/vcgt/ndin: nichts melden
    plain = tmp_path / "srgb.png"
    Image.new("RGB", (8, 8)).save(plain, icc_profile=_icc_display(0, screen=False))
    assert icc.GROUP not in inspect_path(plain, O).groups
    assert icc.pnp_id(0x10AC) == "DEL"


def test_zufallstreffer_in_komprimierten_daten():
    # „PK\3\4“ mit unmöglicher Version/Methode (wie mitten in H.264-Daten) ist keine eingebettete ZIP-Datei
    junk = b"\x00" * 64 + b"PK\x03\x04\x10\x22\x65\x43\xfa\x00" + b"\xa5" * 40
    found, _ = signatures.scan_embedded(junk, len(junk), "mp4", None, 1 << 20)
    assert found == []
    buf = io.BytesIO()
    import zipfile
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("a.txt", "x")
    data = b"\x00" * 64 + buf.getvalue()
    found, _ = signatures.scan_embedded(data, len(data), "mp4", None, 1 << 20)
    assert [k for _, _, k, _ in found] == ["zip"]
    # Netzwerkpfad: zufällige Bytes „\\a\[&“ nein, echter UNC-Pfad ja
    unc = next(rx for name, rx, _, _ in strings.CATEGORIES if name == "Netzwerkpfad (Rechnername)")
    assert not unc.search(b"\x01\\\\a\\[&\x02")
    assert unc.search(b"\x00\\\\nas-01\\Fotos$\\2026\\bild.jpg\x00").group() == b"\\\\nas-01\\Fotos$\\2026\\bild.jpg"


def test_endung_ohne_passenden_inhalt_und_whatsapp_ptt(tmp_path):
    p = tmp_path / "ton.wav"
    p.write_bytes(bytes(range(256)) * 40)  # Rohdaten ohne RIFF-Kopf
    r = inspect_path(p, O)
    assert r.kind == "unknown"
    assert any("passt nicht" in str(f.value) and f.risk == RISK_WARN for f in r.groups["Dateityp"])
    p = tmp_path / "WhatsApp Ptt 2026-01-02 at 03.04.05.ogg"
    p.write_bytes(b"OggS\x00\x02" + b"\x00" * 100)
    r = inspect_path(p, O)
    assert "WhatsApp" in " ".join(str(f.value) for f in r.groups.get("Dateiname", []))
