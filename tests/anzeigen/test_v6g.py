"""V6g: SQLite (Kopf, Tabellen, gelöschte Reste, WAL, Journal). Selbst gebaute Datenbanken, ausgedachte Werte."""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
import struct

from remmeta.core.detect import detect
from remmeta.inspect import inspect_path
from remmeta.inspect.base import Options
from remmeta.inspect.model import RISK_WARN

PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
                    "0000000d4944415478da63f8cfc0f01f0005000201a5f6a1b80000000049454e44ae426082")


def _vals(rep, group: str) -> dict[str, list]:
    out: dict[str, list] = {}
    for f in rep.groups.get(group, []):
        out.setdefault(f.name, []).append(f)
    return out


def _sha(p) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def test_datenbank_mit_geloeschten_resten(tmp_path):
    p = tmp_path / "places.sqlite"
    con = sqlite3.connect(p)
    con.executescript("""
        PRAGMA secure_delete=OFF; PRAGMA user_version=77;
        CREATE TABLE moz_places (id INTEGER PRIMARY KEY, url TEXT, title TEXT, icon BLOB);
        CREATE TABLE moz_historyvisits (id INTEGER PRIMARY KEY, place_id INT, visit_date INT);
    """)
    for i in range(400):
        con.execute("INSERT INTO moz_places (url, title) VALUES (?, ?)",
                    (f"https://rmcanary-shop.example/artikel/{i}", f"Canary Artikel Nummer {i:04d}"))
    con.execute("INSERT INTO moz_places (url, title, icon) VALUES (?, ?, ?)",
                ("file:///C:/Users/rmcanaryuser/Desktop/notizen.html", "Notizen von rmcanary@example.org", PNG))
    con.execute("INSERT INTO moz_historyvisits (place_id, visit_date) VALUES (1, 1714995000000000)")
    con.execute("INSERT INTO moz_historyvisits (place_id, visit_date) VALUES (2, 1715100000000000)")
    con.commit()
    con.execute("DELETE FROM moz_places WHERE id BETWEEN 100 AND 299")  # ganze Seiten → Freelist
    con.execute("DELETE FROM moz_places WHERE id = 5")  # einzelner Eintrag → freier Block
    con.commit()
    con.close()
    before = _sha(p)

    assert detect(p).kind == "sqlite"
    rep = inspect_path(p, Options(engines=False))
    assert not rep.errors, rep.errors
    assert _sha(p) == before and not (tmp_path / "places.sqlite-shm").exists()  # nichts verändert

    db = _vals(rep, "SQLite-Datenbank")
    assert db["Programm (Vermutung)"][0].value.startswith("Firefox/Thunderbird: Verlauf")
    assert db["Textkodierung"][0].value == "UTF-8"
    assert db["Benutzer-Version (user_version)"][0].value == "77"
    assert db["Zuletzt geschrieben mit SQLite"][0].value == sqlite3.sqlite_version
    tab = _vals(rep, "SQLite: Tabellen")
    assert tab["moz_places"][0].value.startswith("200 Datenzeilen")
    content = _vals(rep, "SQLite: Inhalte")
    assert "rmcanary@example.org" in [f.value for f in content["E-Mail-Adresse"]]
    assert content["Benutzername aus Pfad"][0].value == "rmcanaryuser"
    assert content["Besuchte Seiten"][0].value.startswith("2 Einträge vom 2024-05-06")
    dele = _vals(rep, "SQLite: gelöschte Reste")
    texts = [f.value for f in dele["Gelöschter Text"]]
    assert any("Canary Artikel Nummer 0005" in t for t in texts)  # aus einem freien Block
    assert any("Nummer 01" in t or "Nummer 02" in t for t in texts)  # aus der Freelist
    assert not any("Nummer 0300" in t for t in texts)  # noch vorhandene Einträge zählen nicht als gelöscht
    assert dele["Gelöschter Text"][0].risk == RISK_WARN
    assert "moz_places: 201" in dele["Lücken in der Nummerierung"][0].value
    assert any("Textreste gelöschter Einträge" in w for w in rep.warnings)
    assert any("SQLite-BLOB" in c.origin and c.kind == "png" for c in rep.children)


def test_wal_und_journal(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    db = src / "app.db"
    con = sqlite3.connect(db)
    con.executescript("PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0;"
                      "CREATE TABLE android_metadata (locale TEXT); INSERT INTO android_metadata VALUES ('de_DE');"
                      "PRAGMA wal_checkpoint(TRUNCATE);")
    con.execute("CREATE TABLE notizen (id INTEGER PRIMARY KEY, text TEXT)")
    con.execute("INSERT INTO notizen (text) VALUES ('Geheime Canary-Notiz nur in der WAL')")
    con.commit()
    out = tmp_path / "out"
    out.mkdir()
    for name in ("app.db", "app.db-wal"):  # Kopie, solange die Verbindung offen ist (WAL noch nicht übernommen)
        shutil.copyfile(src / name, out / name)
    con.close()

    p = out / "app.db"
    rep = inspect_path(p, Options(engines=False))
    assert not rep.errors, rep.errors
    db_ = _vals(rep, "SQLite-Datenbank")
    assert db_["Journal-Modus"][0].value.startswith("WAL")
    assert db_["Gebietsschema (Android)"][0].value == "de_DE"
    assert "app.db-wal" in db_["Begleitdateien daneben"][0].value
    assert "notizen" in _vals(rep, "SQLite: Tabellen")  # Tabelle steht nur in der WAL
    wal = _vals(rep, "SQLite: WAL-Datei")
    assert "gültig in 2 abgeschlossenen" in wal["Frames"][0].value
    assert any("Canary-Notiz" in f.value for f in wal["Text in der WAL-Datei"])
    assert any("noch nicht in die Hauptdatei" in w for w in rep.warnings)

    w = out / "app.db-wal"
    assert detect(w).kind == "sqlite_wal"
    rep = inspect_path(w, Options(engines=False))
    assert not rep.errors, rep.errors
    assert any("Canary-Notiz" in f.value for f in _vals(rep, "SQLite: WAL-Datei")["Text in der WAL-Datei"])

    # Rollback-Journal mit Kopf (Format laut sqlite.org/fileformat.html), eine Seite alter Inhalt
    j = out / "alt.db-journal"
    page = b"\x0d" + bytes(99) + b"Alter Canary-Eintrag vor der Aenderung" + bytes(4096 - 138)
    j.write_bytes(bytes.fromhex("d9d505f920a163d7") + struct.pack(">iIIII", 1, 7, 3, 512, 4096) + bytes(484)
                  + struct.pack(">I", 2) + page + struct.pack(">I", 0))
    assert detect(j).kind == "sqlite_journal"
    rep = inspect_path(j, Options(engines=False))
    jr = _vals(rep, "SQLite: Rollback-Journal")
    assert jr["Kopf"][0].value.startswith("1 Seiten gesichert")
    assert any("Alter Canary-Eintrag" in f.value for f in jr["Text aus alter Fassung"])
