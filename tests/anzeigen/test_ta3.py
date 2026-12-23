"""TA3: Randfälle Verknüpfungen, E-Mail, Outlook. Nur ausgedachte Testdaten (Canary-Werte, Dokumentations-IPs)."""

from __future__ import annotations

import struct
import uuid

from test_v6e import MSG_CLSID, _obj

from remmeta.core.detect import detect
from remmeta.inspect import inspect_path
from remmeta.inspect.base import Options
from remmeta.inspect.model import RISK_WARN
from remmeta.inspect.special.olewrite import build_ole
from remmeta.inspect.summary import damage_hints

G_LNK = "Verknüpfung (LNK)"
G_URL = "Internetverknüpfung (URL)"
G_MSG = "Outlook-Nachricht (MSG)"
_CLSID = bytes.fromhex("0114020000000000c000000000000046")
_MY_PC = uuid.UUID("20D04FE0-3AEA-1069-A2D8-08002B30309D").bytes_le


def _vals(report, group: str, name: str) -> list[str]:
    return [str(f.value) for f in report.groups.get(group, []) if f.name == name]


def _file_item(short: str, long: str) -> bytes:
    """Datei-Element (0x32) mit Kurznamen und Erweiterung 0xBEEF0004 (Version 9) mit langem Namen."""
    name = short.encode("ascii") + b"\x00"
    name += b"\x00" * (len(name) % 2)
    body = struct.pack("<BBIIH", 0x32, 0, 3, 0, 0x20) + name
    off = 2 + len(body)
    ext = struct.pack("<HIIIH", 9, 0xBEEF0004, 0, 0, 0x2E) + b"\x00" * 18 + struct.pack("<HII", 0, 0, 0)
    ext += long.encode("utf-16-le") + b"\x00\x00"
    ext = struct.pack("<H", len(ext) + 4) + ext + struct.pack("<H", off)
    body += ext
    return struct.pack("<H", 2 + len(body)) + body


def _lnk_with_idlist(args: str) -> bytes:
    items = struct.pack("<HBB", 0x14, 0x1F, 0x50) + _MY_PC
    items += struct.pack("<HB", 0x19, 0x2F) + b"C:\\".ljust(22, b"\x00")
    items += _file_item("GRE~1.TXT", "Größe Übung.txt")
    idlist = struct.pack("<H", len(items) + 2) + items + b"\x00\x00"
    flags = 0x01 | 0x20 | 0x80  # HasLinkTargetIDList, HasArguments, IsUnicode
    header = struct.pack("<I16sII3QIiIHHII", 0x4C, _CLSID, flags, 0x20, 0, 0, 0, 3, 0, 1, 0x064E, 0, 0, 0)
    return header + idlist + struct.pack("<H", len(args)) + args.encode("utf-16-le") + b"\x00\x00\x00\x00"


def test_lnk_long_names_hotkey_hidden_args_truncated(tmp_path):
    raw = _lnk_with_idlist("-w hidden" + " " * 200 + "-c RMCANARY")
    p = tmp_path / "ziel.lnk"
    p.write_bytes(raw)
    r = inspect_path(p, Options(engines=False))
    assert _vals(r, G_LNK, "Ziel laut Shell-Elementen") == ["Dieser PC › C:\\ › Größe Übung.txt"]
    assert _vals(r, G_LNK, "Tastenkürzel") == ["Strg+Alt+N"]
    assert _vals(r, G_LNK, "Argumente") == ["-w hidden [… 200 Leerzeichen …] -c RMCANARY"]
    assert any("verdächtigen Argumenten" in w for w in r.all_warnings())
    assert not damage_hints(r)
    for n in (40, len(raw) - 30):
        q = tmp_path / f"kurz{n}.lnk"
        q.write_bytes(raw[:n])
        assert any("vorzeitig" in h for h in damage_hints(inspect_path(q, Options(engines=False)))), n


def test_url_utf16_and_property_types(tmp_path):
    p = tmp_path / "seite.url"
    p.write_bytes("[InternetShortcut]\r\nURL=https://example.org/ü\r\n[{000214A1-0000-0000-C000-000000000046}]\r\n"
                  "Prop4=31,RMCANARY Titel\r\nProp16=31,Seitentitel\r\n"
                  "[{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}]\r\nProp12=2\r\n".encode("utf-16"))
    assert detect(p).kind == "url_shortcut"  # „FF FE“ + „[“ sah wie ein MP3-Rahmen aus
    r = inspect_path(p, Options(engines=False))
    assert _vals(r, G_URL, "Adresse") == ["https://example.org/ü"]
    assert _vals(r, G_URL, "Titel") == ["Seitentitel"]
    assert not _vals(r, G_URL, "Letzter Besuch")  # Text passt nicht zu einer Zeit-Eigenschaft
    assert _vals(r, G_URL, "Eigenschaft {9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3} 12") == ["2"]
    txt = tmp_path / "notiz.txt"
    txt.write_bytes("[Notizen] Text in UTF-16".encode("utf-16"))
    assert detect(txt).kind != "mp3"


def test_eml_edge_cases(tmp_path):
    p = tmp_path / "web.eml"
    p.write_bytes(
        b"Received: from [2001:db8::77] (helo=RMCANARY-LAPTOP) by webmail.example.org with HTTP; "
        b"Tue, 07 May 2024 09:10:12 +0200\r\nTo: x@example.net\r\nSubject: Gr\xfc\xdfe\r\n"
        b"Date: Tue, 07 May 2024 09:10:11 +0200\r\nMIME-Version: 1.0\r\n"
        b'Content-Type: multipart/mixed; boundary="B"\r\n\r\n--B\r\nContent-Type: text/plain\r\n\r\nx\r\n'
        b'--B\r\nContent-Type: text/plain\r\nContent-Disposition: attachment; '
        b'filename="C:\\Users\\RMCANARY_USER\\notiz.txt"\r\n\r\nnotiz\r\n'
        b"--B\r\nContent-Type: text/calendar\r\n\r\nBEGIN:VCALENDAR\r\nLOCATION:RMCANARY Raum\r\nEND:VCALENDAR\r\n"
        b'--B\r\nContent-Type: application/pkcs7-mime; smime-type=enveloped-data\r\n'
        b"Content-Transfer-Encoding: base64\r\n\r\nMIAGCSqGSIb3DQEHA6CAMIACAQAxggE=\r\n--B--\r\n")
    r = inspect_path(p, Options(engines=False))
    assert _vals(r, "E-Mail", "Betreff") == ["Grüße"]  # 8 Bit ohne Kodierungsangabe
    assert _vals(r, "E-Mail: Serverweg", "Rechnername des Absenders") == ["RMCANARY-LAPTOP"]
    assert _vals(r, "E-Mail: Aufbau", "Anhangname mit Pfad") == ["C:\\Users\\RMCANARY_USER\\notiz.txt"]
    assert "E-Mail ist verschlüsselt: nur die Kopfzeilen sind lesbar" in r.warnings
    assert any(c.name.endswith(".ics") for c in r.children)
    # Kopfblock ohne From:/Received: wird trotzdem als E-Mail erkannt
    q = tmp_path / "ohne_from.eml"
    q.write_bytes(b"To: x@example.net\r\nSubject: Hallo\r\nDate: Tue, 07 May 2024 09:10:11 +0200\r\n\r\nText\r\n")
    assert detect(q).kind == "email"


def test_mbox_labels_and_unreadable(tmp_path):
    p = tmp_path / "takeout.mbox"
    p.write_bytes(b"".join(
        b"From 17981234567890%d@xxx Tue May 07 09:10:11 +0000 2024\nX-GM-THRID: 1\n"
        b"X-Gmail-Labels: Posteingang,RMCANARY-Label\nFrom: a@example.org\nSubject: s\n\nText\n\n" % i
        for i in range(2)))
    r = inspect_path(p, Options(engines=False))
    assert _vals(r, "Mail-Postfach (mbox)", "Gmail-Labels") == ["Posteingang (2); RMCANARY-Label (2)"]
    q = tmp_path / "kaputt.mbox"
    q.write_bytes(b"From \nSubject: ohne Trennzeile mit Datum\n\nText\n")
    r = inspect_path(q, Options(engines=False))
    assert r.kind == "mbox" and any("keine Nachrichten" in h for h in damage_hints(r))


def _msg(strings: dict[int, str], header: int = 32) -> dict[str, bytes]:
    return _obj("", header, strings, {})


def test_msg_contact_rest_and_integrity(tmp_path):
    p = tmp_path / "kontakt.msg"
    p.write_bytes(build_ole(_msg({0x001A: "IPM.Contact", 0x3001: "RMCANARY Kontakt", 0x3A1C: "+49 30 1234567",
                                  0x3A16: "RMCANARY GmbH", 0x6610: "RMCANARY unbekannt"}), {"": MSG_CLSID}))
    r = inspect_path(p, Options(engines=False))
    item = "Outlook-Nachricht: Termin/Kontakt"
    assert _vals(r, item, "Mobiltelefon") == ["+49 30 1234567"]
    assert r.field(item, "Firma").risk == RISK_WARN
    assert _vals(r, "Outlook-Nachricht: weitere Eigenschaften", "Eigenschaft 0x6610") == ["RMCANARY unbekannt"]
    assert not damage_hints(r)

    streams = _msg({0x001A: "IPM.Note", 0x0037: "Betreff"})
    del streams["__substg1.0_0037001F"]
    q = tmp_path / "fehlt.msg"
    q.write_bytes(build_ole(streams, {"": MSG_CLSID}))
    assert any("ohne Datenstrom" in h for h in damage_hints(inspect_path(q, Options(engines=False))))

    e = tmp_path / "leer.msg"
    e.write_bytes(build_ole({"__properties_version1.0": b"\x00" * 32}, {"": MSG_CLSID}))
    r = inspect_path(e, Options(engines=False))
    assert _vals(r, G_MSG, "Hinweis") and not any("verrät" in w for w in r.warnings)
