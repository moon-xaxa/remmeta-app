"""V6e: Outlook-Nachrichten .msg. Selbst gebaute MSG-Dateien mit ausgedachten Werten (Canary, Dokumentations-IPs)."""

from __future__ import annotations

import datetime as dt
import struct
import uuid

from remmeta.inspect import inspect_path
from remmeta.inspect.base import Options
from remmeta.inspect.model import RISK_WARN
from remmeta.inspect.special.olewrite import build_ole

G = "Outlook-Nachricht (MSG)"
G_RCPT = "Outlook-Nachricht: Empfänger"
G_ATT = "Outlook-Nachricht: Anhänge"
G_ITEM = "Outlook-Nachricht: Termin/Kontakt"
MSG_CLSID = "00020D0B-0000-0000-C000-000000000046"
PS_PUBLIC = 2
PSETID_APPT = "00062002-0000-0000-C000-000000000046"

HEADERS = """Received: from mx.example.net (mx.example.net [198.51.100.7])
\tby mail.example.org with ESMTPS id abc; Mon, 6 May 2024 07:08:12 +0000
Received: from RMCANARY-PC (p5abc.dip.example.com [203.0.113.45])
\tby mx.example.net with ESMTPSA id xyz; Mon, 6 May 2024 09:08:10 +0200
From: RM Canary <rmcanary@example.org>
To: Empfaenger <rmcanary.to@example.org>
Subject: Gruesse rmcanary
Date: Mon, 6 May 2024 09:08:09 +0200
X-Mailer: Microsoft Outlook 16.0
"""


def _ft(d: dt.datetime) -> bytes:
    return struct.pack("<q", int((d - dt.datetime(1601, 1, 1, tzinfo=dt.UTC)).total_seconds() * 10_000_000))


def _u(s: str) -> bytes:
    return s.encode("utf-16-le") + b"\x00\x00"


def _obj(prefix: str, header: int, strings: dict[int, str], fixed: dict[int, tuple[int, bytes]],
         binary: dict[int, bytes] | None = None) -> dict[str, bytes]:
    """Streams einer MAPI-Ablage: Eigenschaften-Stream + __substg1.0-Streams."""
    out: dict[str, bytes] = {}
    entries = b""
    for pid, s in strings.items():
        out[f"{prefix}__substg1.0_{pid:04X}001F"] = _u(s)
        entries += struct.pack("<II", pid << 16 | 0x001F, 6) + struct.pack("<II", len(_u(s)), 0)
    for pid, data in (binary or {}).items():
        out[f"{prefix}__substg1.0_{pid:04X}0102"] = data
        entries += struct.pack("<II", pid << 16 | 0x0102, 6) + struct.pack("<II", len(data), 0)
    for pid, (ptype, val) in fixed.items():
        entries += struct.pack("<II", pid << 16 | ptype, 6) + val.ljust(8, b"\x00")
    out[f"{prefix}__properties_version1.0"] = b"\x00" * header + entries
    return out


def _nameid() -> dict[str, bytes]:
    """Benannte Eigenschaften: 0x8000 = PS_PUBLIC_STRINGS „Keywords“, 0x8001 = Termin 0x8208 (Ort)."""
    strings = struct.pack("<I", len("Keywords") * 2) + "Keywords".encode("utf-16-le")
    entries = struct.pack("<II", 0, (0 << 16) | (PS_PUBLIC << 1) | 1)
    entries += struct.pack("<II", 0x8208, (1 << 16) | (3 << 1))
    return {"__nameid_version1.0/__substg1.0_00020102": uuid.UUID(PSETID_APPT).bytes_le,
            "__nameid_version1.0/__substg1.0_00030102": entries,
            "__nameid_version1.0/__substg1.0_00040102": strings}


def build_msg() -> bytes:
    t_sent = dt.datetime(2024, 5, 6, 7, 8, 9, tzinfo=dt.UTC)
    t_reply = dt.datetime(2024, 5, 7, 12, 0, 0, tzinfo=dt.UTC)
    streams = _obj("", 32, {
        0x001A: "IPM.Note", 0x0037: "Gruesse rmcanary", 0x0C1A: "RM Canary",
        0x0C1F: "/O=RMCANARYORG/OU=EXCHANGE ADMINISTRATIVE GROUP/CN=RECIPIENTS/CN=rmcanary1",
        0x5D01: "rmcanary@example.org", 0x0E04: "Empfaenger", 0x3FFA: "RM Canary Bearbeiter",
        0x007D: HEADERS.replace("\n", "\r\n"), 0x1035: "<0123456789abcdef@example.org>",
    }, {
        0x0039: (0x0040, _ft(t_sent)), 0x1082: (0x0040, _ft(t_reply)), 0x1081: (0x0003, struct.pack("<i", 102)),
        0x0E07: (0x0003, struct.pack("<i", 0x01 | 0x10)), 0x3FF1: (0x0003, struct.pack("<i", 1031)),
    }, {0x1013: b'<p>Hallo</p><img src="https://track.example.com/o.gif" width="1" height="1">'})
    streams["__substg1.0_8000101F"] = struct.pack("<I", 16)
    streams["__substg1.0_8000101F-00000000"] = _u("rmcanary-projekt")
    streams.update(_nameid())
    streams.update(_obj("__recip_version1.0_#00000000/", 8, {
        0x3001: "Empfaenger", 0x3003: "rmcanary.to@example.org", 0x3002: "SMTP"}, {0x0C15: (0x0003, b"\x01")}))
    streams.update(_obj("__attach_version1.0_#00000000/", 8, {
        0x3707: "bericht.pdf", 0x370D: "C:\\Users\\rmcanary\\Documents\\bericht.pdf", 0x370E: "application/pdf"},
        {0x3705: (0x0003, b"\x01")}, {0x3701: b"%PDF-1.4\n% rmcanary\n%%EOF\n"}))
    # eingebettete Nachricht (Kopf 24 Bytes) als Anhang
    inner = _obj("__attach_version1.0_#00000001/__substg1.0_3701000D/", 24, {
        0x001A: "IPM.Note", 0x0037: "alt", 0x0C1A: "RM Canary Alt", 0x5D01: "rmcanary.old@example.org"}, {})
    streams.update(inner)
    streams.update(_obj("__attach_version1.0_#00000001/", 8, {0x3001: "alt"}, {0x3705: (0x0003, b"\x05")}))
    return build_ole(streams, {"": MSG_CLSID})


def _vals(report, group: str, name: str) -> list[str]:
    return [str(f.value) for f in report.groups.get(group, []) if f.name == name]


def test_msg(tmp_path):
    p = tmp_path / "nachricht.msg"
    p.write_bytes(build_msg())
    r = inspect_path(p, Options(engines=False))
    assert not r.errors, r.errors
    assert _vals(r, G, "Art") == ["E-Mail (IPM.Note)"]
    assert _vals(r, G, "Von") == ["RM Canary <rmcanary@example.org>"]
    exch = [f for f in r.groups[G] if f.name == "Von (Exchange-Adresse)"]
    assert exch and exch[0].risk == RISK_WARN and "RMCANARYORG" in exch[0].note and "rmcanary1" in exch[0].note
    assert _vals(r, "E-Mail", "Gesendet") == ["2024-05-06 07:08:09 UTC"]  # aus den Kopfzeilen, nicht doppelt
    assert not _vals(r, G, "Gesendet")
    assert _vals(r, G, "Zuletzt beantwortet") == ["2024-05-07 12:00:00 UTC"]
    assert _vals(r, G, "Status") == ["gelesen, mit Anhängen"]
    assert _vals(r, G, "Zuletzt geändert von") == ["RM Canary Bearbeiter"]
    assert _vals(r, G, "Kategorien") == ["rmcanary-projekt"]
    assert _vals(r, G, "Sprache (Gebietsschema)")[0].startswith("de_DE")
    assert _vals(r, G, "Zählpixel") == ["1"]
    assert _vals(r, G_RCPT, "An (1)") == ["Empfaenger <rmcanary.to@example.org>"]
    # Internet-Kopfzeilen wie bei .eml ausgewertet
    assert _vals(r, "E-Mail: Serverweg", "IP-Adresse des Absenders") == ["203.0.113.45"]
    assert _vals(r, "E-Mail", "Mail-Programm (X-Mailer)") == ["Microsoft Outlook 16.0"]
    assert "C:\\Users\\rmcanary\\Documents\\bericht.pdf" in " ".join(_vals(r, G_ATT, "Anhang 1: Pfad"))
    names = {c.name: c for c in r.children}
    assert "bericht.pdf" in names and names["bericht.pdf"].kind == "pdf"
    inner = names["alt.msg"]
    assert _vals(inner, G, "Von") == ["RM Canary Alt <rmcanary.old@example.org>"]
    assert not any(k.startswith("Eingebettetes") for k in r.groups)  # OleDetails löst bei MSG nichts heraus


def test_msg_termin(tmp_path):
    streams = _obj("", 32, {0x001A: "IPM.Appointment", 0x0037: "Treffen rmcanary"}, {})
    streams["__substg1.0_8001001F"] = _u("Raum rmcanary 4")
    streams["__properties_version1.0"] += struct.pack("<II", 0x8001 << 16 | 0x001F, 6) + b"\x00" * 8
    streams.update(_nameid())
    p = tmp_path / "termin.msg"
    p.write_bytes(build_ole(streams, {"": MSG_CLSID}))
    r = inspect_path(p, Options(engines=False))
    assert _vals(r, G, "Art") == ["Termin (IPM.Appointment)"]
    assert _vals(r, G_ITEM, "Ort") == ["Raum rmcanary 4"]


def test_msg_kaputt(tmp_path):
    streams = {"__properties_version1.0": b"\x00" * 37, "__substg1.0_0037001F": b"\xff\xfe\x00",
               "__nameid_version1.0/__substg1.0_00030102": b"\x01\x02\x03\x04\xff\xff\xff\xff\x00",
               "__attach_version1.0_#00000000/__properties_version1.0": b"\x01"}
    p = tmp_path / "kaputt.msg"
    p.write_bytes(build_ole(streams, {"": MSG_CLSID}))
    r = inspect_path(p, Options(engines=False))
    assert not r.errors, r.errors
    assert G_ATT in r.groups
