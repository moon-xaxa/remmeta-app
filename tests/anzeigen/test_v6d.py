"""V6d: E-Mail .eml und Postfach .mbox. Nur ausgedachte Testdaten (Canary-Werte, Dokumentations-IP-Bereiche)."""

from __future__ import annotations

import base64

from remmeta.inspect import inspect_path
from remmeta.inspect.base import Options
from remmeta.inspect.model import RISK_WARN

G = "E-Mail"
G_ROUTE = "E-Mail: Serverweg"
G_PARTS = "E-Mail: Aufbau"
G_MBOX = "Mail-Postfach (mbox)"

_ATT = base64.b64encode(b"%PDF-1.4\n% rmcanary\n%%EOF\n").decode()
EML = f"""Received: from mx.example.net (mx.example.net [198.51.100.7])
\tby mail.example.org with ESMTPS id abc123
\tfor <rmcanary.to@example.org>; Mon, 6 May 2024 07:08:12 +0000
Received: from RMCANARY-PC (p5abc.dip.example.com [203.0.113.45])
\tby mx.example.net with ESMTPSA id xyz;
\tMon, 6 May 2024 09:08:10 +0200
From: RM Canary <rmcanary@example.org>
To: Empfaenger <rmcanary.to@example.org>
Subject: =?utf-8?q?Gr=C3=BC=C3=9Fe_rmcanary?=
Date: Mon, 6 May 2024 09:08:09 +0200
Message-ID: <0123456789abcdef@example.org>
Disposition-Notification-To: rmcanary@example.org
Thread-Index: AdqfhJ7yAAAAAAAAAAAAAAAAAAAAAA==
MIME-Version: 1.0
Content-Type: multipart/mixed; boundary="------------ABCDEFGHIJKLMNOPQRSTUVWX"

--------------ABCDEFGHIJKLMNOPQRSTUVWX
Content-Type: text/html; charset=utf-8

<p>Hallo</p><img src="https://track.example.com/o.gif?u=1" width="1" height="1">
--------------ABCDEFGHIJKLMNOPQRSTUVWX
Content-Type: application/pdf; name="bericht.pdf"
Content-Disposition: attachment; filename="bericht.pdf";
 creation-date="Fri, 3 May 2024 10:00:00 +0200"
Content-Transfer-Encoding: base64

{_ATT}
--------------ABCDEFGHIJKLMNOPQRSTUVWX
Content-Type: message/rfc822

From: Alt <rmcanary.old@example.org>
Subject: alt
Date: Sun, 5 May 2024 10:00:00 +0000

vorher
--------------ABCDEFGHIJKLMNOPQRSTUVWX--
""".replace("\n", "\r\n").encode()


def _vals(report, group: str, name: str) -> list[str]:
    return [str(f.value) for f in report.groups.get(group, []) if f.name == name]


def test_eml(tmp_path):
    p = tmp_path / "nachricht.eml"
    p.write_bytes(EML)
    r = inspect_path(p, Options(engines=False))
    assert r.kind == "email"
    assert _vals(r, G, "Betreff") == ["Grüße rmcanary"]
    assert r.field(G, "Von").risk == RISK_WARN
    assert _vals(r, G, "Zeitzone des Absenders") == ["UTC+02:00 (MESZ)"]
    assert _vals(r, G, "Lesebestätigung an") == ["rmcanary@example.org"]
    assert _vals(r, G, "Mail-Programm (Vermutung)") == ["Thunderbird"]
    assert _vals(r, G, "Verlauf begonnen (Thread-Index)")[0].endswith("UTC")
    # Serverweg: älteste Station zuerst, Einlieferung mit Anmeldung verrät IP und Rechnername
    assert _vals(r, G_ROUTE, "Stationen") == ["2"]
    assert _vals(r, G_ROUTE, "IP-Adresse des Absenders") == ["203.0.113.45"]
    assert _vals(r, G_ROUTE, "Rechnername des Absenders") == ["RMCANARY-PC"]
    assert r.field(G_ROUTE, "Station 2").value.endswith("+2 s")
    assert _vals(r, G_PARTS, "Zählpixel") == ["1"]
    assert _vals(r, G_PARTS, "bericht.pdf: erstellt") == ["2024-05-03 08:00:00 UTC"]
    kids = {c.name: c for c in r.children}
    assert kids["bericht.pdf"].kind == "pdf"
    assert kids["weitergeleitet.eml"].kind == "email"
    assert _vals(kids["weitergeleitet.eml"], G, "Von") == ["Alt <rmcanary.old@example.org>"]


def test_mbox(tmp_path):
    p = tmp_path / "Inbox"
    p.write_bytes(b"From - Mon May 06 07:08:09 2024\r\nX-Mozilla-Status: 0001\r\nFrom: a@example.org\r\n"
                  b"Subject: eins\r\nDate: Mon, 6 May 2024 07:08:09 +0000\r\n\r\nText\r\n>From me\r\n\r\n"
                  b"From - Tue May 07 07:08:09 2024\r\nX-Mozilla-Status: 0009\r\nFrom: rmcanary@example.org\r\n"
                  b"Subject: geheim\r\nDate: Tue, 7 May 2024 07:08:09 +0000\r\n\r\ngeloescht\r\n")
    r = inspect_path(p, Options(engines=False))
    assert r.kind == "mbox"
    assert _vals(r, G_MBOX, "Nachrichten") == ["2"]
    assert _vals(r, G_MBOX, "Gelöschte Nachrichten") == ["1"]
    assert _vals(r, G_MBOX, "Erzeugt von (Vermutung)") == ["Thunderbird"]
    assert [c.kind for c in r.children] == ["email", "email"]
    assert _vals(r.children[1], G, "Thunderbird-Status") == ["gelesen, gelöscht"]


def test_eml_broken(tmp_path):
    p = tmp_path / "kaputt.eml"
    p.write_bytes(b"From: =?utf-8?b?!!!?= <x\r\nSubject: =?bad?q?x?=\r\nDate: gestern\r\nReceived: murks\r\n"
                  b"Content-Type: multipart/mixed; boundary=\"b\"\r\n\r\n--b\r\nContent-Type: text/plain\r\n\r\nx")
    r = inspect_path(p, Options(engines=False))  # darf nicht abstürzen
    assert r.kind == "email"
    assert not r.errors
