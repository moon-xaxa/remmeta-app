"""V6c: Verknüpfungen .lnk und .url. Nur ausgedachte Testdaten (Canary-Werte)."""

from __future__ import annotations

from fixtures_v6c import CANARY_LABEL, CANARY_PC, CANARY_TARGET, make_lnk
from remmeta.inspect import inspect_path
from remmeta.inspect.base import Options
from remmeta.inspect.model import RISK_WARN

G_LNK = "Verknüpfung (LNK)"
G_URL = "Internetverknüpfung (URL)"


def _vals(report, group: str, name: str) -> list[str]:
    return [str(f.value) for f in report.groups.get(group, []) if f.name == name]


def test_lnk(tmp_path):
    p = tmp_path / "geheim.txt.lnk"
    p.write_bytes(make_lnk(args="-NoP -enc AAAA"))
    r = inspect_path(p, Options(engines=False))
    assert r.kind == "lnk"
    assert _vals(r, G_LNK, "Ziel") == [CANARY_TARGET]
    assert _vals(r, G_LNK, "Laufwerkstyp")[0].startswith("Wechseldatenträger")
    assert _vals(r, G_LNK, "Laufwerks-Seriennummer") == ["1234-ABCD"]
    assert _vals(r, G_LNK, "Laufwerksname") == [CANARY_LABEL]
    pc = r.field(G_LNK, "Rechnername")
    assert pc.value == CANARY_PC and pc.risk == RISK_WARN
    mac = r.field(G_LNK, "MAC-Adresse")
    assert mac.value == "00:11:22:33:44:AA" and mac.risk == RISK_WARN
    assert _vals(r, G_LNK, "Zeitpunkt der Datei-Kennung") == ["2024-05-06 07:08:09 UTC"]
    assert _vals(r, G_LNK, "Ziel erstellt") == ["2024-05-06 07:08:09 UTC"]
    assert any("verdächtigen Argumenten" in w for w in r.all_warnings())


def test_lnk_broken_and_appended(tmp_path):
    p = tmp_path / "kaputt.lnk"
    p.write_bytes(make_lnk()[:120])
    r = inspect_path(p, Options(engines=False))  # darf nicht abstürzen
    assert r.kind == "lnk"
    p2 = tmp_path / "anhang.lnk"
    p2.write_bytes(make_lnk(appended=b"PK\x03\x04" + b"x" * 60))
    r2 = inspect_path(p2, Options(engines=False))
    assert _vals(r2, G_LNK, "Daten nach dem Ende") == ["64 B"]


def test_url(tmp_path):
    p = tmp_path / "Seite.url"
    p.write_text("[{000214A0-0000-0000-C000-000000000046}]\r\nProp3=19,11\r\n"
                 "[InternetShortcut]\r\nIDList=\r\nURL=https://example.org/?mail=rmcanary@example.org\r\n"
                 "IconFile=C:\\Users\\RMCANARY_USER\\favicon.ico\r\nIconIndex=1\r\n"
                 "Modified=20F06BA06D07BD014D\r\nHotKey=0\r\n", encoding="cp1252")
    r = inspect_path(p, Options(engines=False))
    assert r.kind == "url_shortcut"
    url = r.field(G_URL, "Adresse")
    assert "rmcanary@example.org" in url.value and url.risk == RISK_WARN
    assert _vals(r, G_URL, "Benutzername aus Pfad") == ["RMCANARY_USER"]
    assert _vals(r, G_URL, "Zuletzt geändert")[0].endswith("UTC")
