"""SQLite-Datenbanken und ihre Begleitdateien (`-wal`, `-journal`).

Eine SQLite-Datei verrät oft mehr als ihr sichtbarer Inhalt: **gelöschte Einträge** bleiben in freien Seiten
(Freelist) und im freien Platz der Datenseiten stehen, bis sie überschrieben werden; die WAL-Datei enthält
Änderungen, die noch nicht in die Hauptdatei übernommen sind, und **ältere Fassungen** von Seiten; ein
Rollback-Journal hält den Stand vor der letzten Änderung fest. Dazu kommen Kopfdaten (SQLite-Version des
zuletzt schreibenden Programms, Änderungszähler), das Schema und Hinweise auf das Programm, das die Datenbank
angelegt hat (Browser-Verlauf, Messenger, Fotos …).

Grundsatz 1: Die Datei wird nie verändert. SQLite öffnet sie mit ``mode=ro&immutable=1`` (keine Sperren, keine
``-shm``-Datei); liegt eine WAL-Datei daneben, werden beide in den Temp-Ordner kopiert und dort geöffnet.
"""

from __future__ import annotations

import re
import shutil
import sqlite3
import struct
import time
from pathlib import Path
from typing import Any

from .. import fmt
from ..base import Context, FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult, EmbeddedItem
from ..sensitive import CAT_HIDDEN, CAT_PERSON, CAT_SOFTWARE, CAT_TIME
from .docutil import EMAIL_RE, add_path, user_of_path

G_DB = "SQLite-Datenbank"
G_TAB = "SQLite: Tabellen"
G_CONTENT = "SQLite: Inhalte"
G_DEL = "SQLite: gelöschte Reste"
G_WAL = "SQLite: WAL-Datei"
G_JOURNAL = "SQLite: Rollback-Journal"
G_SHM = "SQLite: WAL-Index (-shm)"

WAL_MAGIC = (b"\x37\x7f\x06\x82", b"\x37\x7f\x06\x83")
JOURNAL_MAGIC = bytes.fromhex("d9d505f920a163d7")
MAX_TABLES = 80  # einzeln aufgeführt
MAX_SAMPLE_ROWS = 500  # je Tabelle für die Inhaltssuche
MAX_FRAGMENTS = 40  # angezeigte Textreste je Gruppe
MAX_BLOBS = 40  # herausgelöste Dateien aus BLOB-Spalten
MAX_COPY = 512 << 20  # Datenbank + WAL zum Öffnen kopieren nur bis hier
TIME_BUDGET = 6.0  # Sekunden für alle SQL-Abfragen einer Datei

_ENC = {1: "UTF-8", 2: "UTF-16 (Little Endian)", 3: "UTF-16 (Big Endian)"}
_APP_IDS = {0x47504B47: "GeoPackage", 0x47503130: "GeoPackage 1.0", 0x47503131: "GeoPackage 1.1",
            0x4D504258: "MBTiles (Kartenkacheln)"}
# (Tabellen, die alle vorhanden sein müssen; „tabelle.spalte“ verlangt zusätzlich die Spalte) → Programm;
# die erste passende Regel gewinnt. Allgemeine Tabellennamen (messages, cookies, meta …) nur mit typischer Spalte.
_APPS: list[tuple[frozenset[str], str]] = [(frozenset(t.split()), label) for t, label in [
    ("moz_places moz_historyvisits", "Firefox/Thunderbird: Verlauf und Lesezeichen (places.sqlite)"),
    ("moz_cookies", "Firefox/Thunderbird: Cookies (cookies.sqlite)"),
    ("moz_formhistory", "Firefox: Formulareingaben (formhistory.sqlite)"),
    ("moz_icons", "Firefox: Seitensymbole (favicons.sqlite)"),
    ("moz_perms", "Firefox: Website-Berechtigungen (permissions.sqlite)"),
    ("webappsstore2", "Firefox: Web-Speicher (webappsstore.sqlite)"),
    ("urls visits downloads", "Chrome/Edge/Chromium: Verlauf und Downloads (History)"),
    ("logins.origin_url meta", "Chrome/Edge/Chromium: gespeicherte Passwörter (Login Data)"),
    ("cookies.host_key meta", "Chrome/Edge/Chromium: Cookies"),
    ("autofill.value_lower", "Chrome/Edge/Chromium: Formulardaten (Web Data)"),
    ("omni_box_shortcuts", "Chrome/Edge/Chromium: Adressleisten-Kürzel (Shortcuts)"),
    ("history_items history_visits", "Safari: Verlauf (History.db)"),
    ("lsquarantineevent", "macOS: Herkunft heruntergeladener Dateien (QuarantineEventsV2)"),
    ("message.handle_id handle chat", "Apple Nachrichten (chat.db/sms.db)"),
    ("ziccloudsyncingobject", "Apple Notizen (NoteStore.sqlite)"),
    ("zasset", "Apple Fotos (Photos.sqlite)"),
    ("zgenericasset", "Apple Fotos (Photos.sqlite, älter)"),
    ("zobject zsource", "Apple: Nutzungsprotokoll (knowledgeC.db)"),
    ("abperson abmultivalue", "Apple Kontakte (AddressBook.sqlitedb)"),
    ("zcallrecord", "Apple Anrufliste (CallHistory.storedata)"),
    ("messages addresses subjects mailboxes", "Apple Mail: Nachrichtenindex (Envelope Index)"),
    ("messages.key_remote_jid", "WhatsApp (msgstore.db)"),
    ("message.chat_row_id jid", "WhatsApp (msgstore.db)"),
    ("wa_contacts", "WhatsApp: Kontakte (wa.db)"),
    ("raw_contacts data accounts", "Android: Kontakte (contacts2.db)"),
    ("sms pdu threads", "Android: SMS und MMS (mmssms.db)"),
    ("messages.chatname contacts accounts conversations", "Skype (main.db, ältere Fassung)"),
    ("activity activityoperation", "Windows-Zeitachse (ActivitiesCache.db)"),
    ("notification.payload handler", "Windows-Benachrichtigungen (wpndatabase.db)"),
    ("adobe_images aglibraryfile", "Adobe Lightroom Classic: Katalog"),
    ("col notes.flds cards", "Anki: Lernkarten"),
    ("books authors books_authors_link", "Calibre: E-Book-Bibliothek (metadata.db)"),
    ("items itemdata creators", "Zotero: Literaturdatenbank"),
    ("gpkg_contents", "GeoPackage (Geodaten)"),
    ("metadata tiles.tile_data", "MBTiles (Kartenkacheln)"),
    ("itemtable.key", "VS Code/Cursor: Zustand (state.vscdb) oder alter Browser-Speicher"),
    ("z_metadata z_primarykey", "Apple-App (Core Data)"),
    ("room_master_table", "Android-App (Room)"),
    ("android_metadata", "Android-App"),
]]
# Zeitraum für bekannte Programme: (Programm-Präfix, SQL für min/max/Anzahl, Umrechnung, Bezeichnung)
_US_1601 = 11644473600_000000


def _from_unix_us(v: float) -> float:
    return v / 1e6


def _from_1601_us(v: float) -> float:
    return (v - _US_1601) / 1e6


def _from_2001_s(v: float) -> float:
    return v + 978307200


def _from_unix_auto(v: float) -> float:
    """Unix-Zeit in s, ms, µs oder ns (an der Größe erkannt; ältere WhatsApp-Fassungen z. B. in Sekunden)."""
    for limit, div in ((1e17, 1e9), (1e14, 1e6), (1e11, 1e3)):
        if abs(v) >= limit:
            return v / div
    return v


def _from_2001_auto(v: float) -> float:
    """Apple-Zeit ab 2001 in Sekunden oder (Nachrichten ab macOS 10.13/iOS 11) Nanosekunden."""
    return (v / 1e9 if abs(v) >= 1e14 else v) + 978307200


_RANGES: list[tuple[str, str, Any, str]] = [
    ("Firefox/Thunderbird: Verlauf", "SELECT min(visit_date), max(visit_date), count(*) FROM moz_historyvisits",
     _from_unix_us, "Besuchte Seiten"),
    ("Chrome/Edge/Chromium: Verlauf", "SELECT min(visit_time), max(visit_time), count(*) FROM visits",
     _from_1601_us, "Besuchte Seiten"),
    ("Chrome/Edge/Chromium: Verlauf", "SELECT min(start_time), max(start_time), count(*) FROM downloads",
     _from_1601_us, "Downloads"),
    ("Safari: Verlauf", "SELECT min(visit_time), max(visit_time), count(*) FROM history_visits",
     _from_2001_s, "Besuchte Seiten"),
    ("macOS: Herkunft", "SELECT min(LSQuarantineTimeStamp), max(LSQuarantineTimeStamp), count(*) "
     "FROM LSQuarantineEvent", _from_2001_s, "Heruntergeladene Dateien"),
    ("WhatsApp (msgstore", "SELECT min(timestamp), max(timestamp), count(*) FROM messages WHERE timestamp > 0",
     _from_unix_auto, "Nachrichten"),
    ("WhatsApp (msgstore", "SELECT min(timestamp), max(timestamp), count(*) FROM message WHERE timestamp > 0",
     _from_unix_auto, "Nachrichten"),
    ("Apple Nachrichten", "SELECT min(date), max(date), count(*) FROM message WHERE date > 0", _from_2001_auto,
     "Nachrichten"),
]


def _app_of(tables: list[tuple[str, str]]) -> str:
    """Programm an Tabellen (und bei allgemeinen Namen an einer typischen Spalte) erkennen."""
    schema = {n.lower(): (s or "").lower() for n, s in tables}
    for need, label in _APPS:
        ok = True
        for tok in need:
            table, _, col = tok.partition(".")
            if table not in schema or (col and not re.search(rf"\b{re.escape(col)}\b", schema[table])):
                ok = False
                break
        if ok:
            return label
    return ""
_BLOB_MAGIC: list[tuple[bytes, str]] = [
    (b"\xff\xd8\xff", "jpg"), (b"\x89PNG\r\n\x1a\n", "png"), (b"GIF8", "gif"), (b"%PDF-", "pdf"),
    (b"bplist00", "plist"), (b"PK\x03\x04", "zip"), (b"RIFF", "riff"), (b"II*\x00", "tif"), (b"MM\x00*", "tif"),
    (b"SQLite format 3\x00", "sqlite"), (b"\x1f\x8b", "gz"), (b"<?xml", "xml"),
]
_UTF8_RUN = re.compile(rb"(?:[\x20-\x7e]|[\xc2-\xdf][\x80-\xbf]|[\xe0-\xef][\x80-\xbf]{2}|[\xf0-\xf4][\x80-\xbf]{3}){6,}")
_UTF16LE_RUN = re.compile(rb"(?:[\x20-\x7e]\x00|[\xa0-\xff]\x00){6,}")
_UTF16BE_RUN = re.compile(rb"(?:\x00[\x20-\x7e]|\x00[\xa0-\xff]){6,}")
_URL_RE = re.compile(r"https?://([A-Za-z0-9.-]+)")


def _u16(b: Any, o: int) -> int:
    return struct.unpack_from(">H", b, o)[0]


def _u32(b: Any, o: int) -> int:
    return struct.unpack_from(">I", b, o)[0]


def _version(n: int) -> str:
    return f"{n // 1000000}.{n // 1000 % 1000}.{n % 1000}" if n else ""


def _trim_record(run: bytes, unit: int) -> bytes:
    """Kopfbyte des Datensatzes vorn und Kopfbytes des nächsten Datensatzes hinten abschneiden.

    Vor einem Text steht im Datensatzkopf sein Typ: ungerade Zahl ≥ 13, Länge in Bytes = (Typ − 13) / 2. Ist dieses
    Byte zufällig lesbar (z. B. „O“ = 33 Bytes), beginnt der gefundene Text damit, und dahinter hängen oft ein, zwei
    lesbare Bytes des folgenden Datensatzes („$e“). Davor können bis zu zwei weitere lesbare Bytes stehen (Kopf
    eines freien Blocks, der den Zellanfang überschrieben hat). Passt die Länge bis auf höchstens 4 Zeichen, wird
    gekürzt. ``unit`` ist die Breite eines Zeichens im Fund (1 bei UTF-8, 2 bei UTF-16 BE mit Nullbyte davor).
    """
    for k in range(3):
        pos = k * unit + unit - 1  # das Typ-Byte selbst
        if pos >= len(run):
            break
        head = run[pos]
        if head < 19 or not head & 1:
            continue
        length = (head - 13) // 2
        rest = len(run) - (k + 1) * unit
        if length >= 3 and length % unit == 0 and 0 <= rest - length <= 4 * unit:
            return run[(k + 1) * unit:(k + 1) * unit + length]
    return run


def _texts(chunk: bytes, enc: int) -> list[str]:
    """Lesbare Texte (ab 6 Zeichen) aus einem Byte-Bereich, in der Kodierung der Datenbank."""
    if enc == 2:  # Kopfbyte steht vor dem Text ohne Nullbyte und gehört nie zum Fund
        return [m.decode("utf-16-le", "replace") for m in _UTF16LE_RUN.findall(chunk)]
    if enc == 3:  # „\x00“ + Kopfbyte sieht aus wie ein Zeichen
        return [_trim_record(m, 2).decode("utf-16-be", "replace") for m in _UTF16BE_RUN.findall(chunk)]
    return [_trim_record(m, 1).decode("utf-8", "replace") for m in _UTF8_RUN.findall(chunk)]


_WORD = re.compile(r"[^\W\d_]{3}")
_HEADER_BYTE = re.compile(r"^.(?=https?://|file:/)")  # Kopfbyte des Datensatzes, das zufällig lesbar ist


def _clean(s: str) -> str:
    """Zufällige Bytefolgen aussortieren (leer zurück): mindestens drei Buchstaben am Stück, keine alte Zeigerliste.

    Alte Zellzeiger (2 Byte, absteigend) sehen bei großen Seiten lesbar aus („zuzOz)z“): jedes zweite Zeichen gleich
    oder um eins verschieden (oberes Byte des Zeigers).
    """
    s = s.strip()
    if len(s) < 6 or not _WORD.search(s) or \
            any(max(map(ord, s[i::2])) - min(map(ord, s[i::2])) <= 1 for i in (0, 1)):
        return ""
    return _HEADER_BYTE.sub("", s)


# --- Dateikopf und Seiten ----------------------------------------------------------------------------------------

class Header:
    def __init__(self, b: Any, size: int):
        ps = _u16(b, 16)
        self.page_size = 65536 if ps == 1 else ps
        self.write_ver, self.reserved = b[18], b[20]
        self.change_counter = _u32(b, 24)
        self.pages_header = _u32(b, 28)
        self.freelist_trunk = _u32(b, 32)
        self.freelist_count = _u32(b, 36)
        self.schema_cookie = _u32(b, 40)
        self.schema_format = _u32(b, 44)
        self.autovacuum = _u32(b, 52)
        self.encoding = _u32(b, 56)
        self.user_version = _u32(b, 60)
        self.incremental = _u32(b, 64)
        self.app_id = _u32(b, 68)
        self.valid_for = _u32(b, 92)
        self.sqlite_version = _u32(b, 96)
        self.usable = self.page_size - self.reserved
        self.pages_file = size // self.page_size if self.page_size else 0
        # Seitenzahl im Kopf gilt nur, wenn „gültig für“ zum Änderungszähler passt (sonst aus der Dateigröße)
        self.pages = self.pages_header if self.pages_header and self.valid_for == self.change_counter \
            else self.pages_file

    @property
    def ok(self) -> bool:
        return 512 <= self.page_size <= 65536 and self.page_size & (self.page_size - 1) == 0


class Scan:
    """Ergebnis der Seitenanalyse: freie Seiten, freier Platz in Datenseiten, Texte."""

    def __init__(self) -> None:
        self.free_pages: list[int] = []
        self.free_with_data = 0
        self.slack_pages = 0  # Datenseiten mit nicht leerem freiem Platz
        self.slack_bytes = 0
        self.freeblocks = 0
        self.btree_pages = 0
        self.deleted: list[str] = []  # Texte aus freiem Platz (Reihenfolge wie in der Datei)
        self.live: set[str] = set()  # Texte aus belegtem Platz
        self.truncated = False


def _freelist(b: Any, h: Header) -> tuple[set[int], dict[int, int]]:
    """Alle Seiten der Freelist; bei Stamm-Seiten (trunk) zusätzlich die Anzahl der Einträge."""
    pages: set[int] = set()
    trunks: dict[int, int] = {}
    trunk = h.freelist_trunk
    while trunk and trunk <= h.pages_file and trunk not in trunks and len(pages) <= h.pages_file:
        off = (trunk - 1) * h.page_size
        nxt, n = _u32(b, off), _u32(b, off + 4)
        n = min(n, (h.usable - 8) // 4)
        trunks[trunk] = n
        pages.add(trunk)
        for i in range(n):
            leaf = _u32(b, off + 8 + 4 * i)
            if 0 < leaf <= h.pages_file:
                pages.add(leaf)
        trunk = nxt
    return pages, trunks


def scan_pages(b: Any, h: Header, limit: int) -> Scan:
    """Alle Seiten durchgehen: Freelist ganz, Datenseiten (B-Bäume) nur den freien Platz als gelöscht werten."""
    s = Scan()
    ps, usable, enc = h.page_size, h.usable, h.encoding
    free, trunks = _freelist(b, h)
    s.free_pages = sorted(free)
    ptrmap: set[int] = set()
    if h.autovacuum:
        step = usable // 5 + 1
        ptrmap = set(range(2, h.pages_file + 1, step))
    lock_page = 1073741824 // ps + 1
    n = min(h.pages_file, max(1, limit // ps))
    s.truncated = n < h.pages_file

    for p in range(1, n + 1):
        off = (p - 1) * ps
        page = bytes(b[off:off + ps])
        if p in free:
            start = 8 + 4 * trunks[p] if p in trunks else 0
            region = page[start:usable]
            if region.strip(b"\x00"):
                s.free_with_data += 1
                s.deleted += _texts(region, enc)
            continue
        if p == lock_page or p in ptrmap:
            continue
        ho = 100 if p == 1 else 0
        t = page[ho] if len(page) > ho else 0
        if t not in (2, 5, 10, 13):
            s.live.update(_texts(page[:usable], enc))  # Überlauf-Seite: belegt
            continue
        hsize = 12 if t in (2, 5) else 8
        first_fb, ncells, content = _u16(page, ho + 1), _u16(page, ho + 3), _u16(page, ho + 5) or 65536
        ptr_end = ho + hsize + 2 * ncells
        if not ptr_end <= content <= usable:
            continue
        s.btree_pages += 1
        holes: list[tuple[int, int]] = []
        if content > ptr_end:
            holes.append((ptr_end, content))
        fb, steps = first_fb, 0
        while fb and fb + 4 <= usable and steps < 1000:
            size = _u16(page, fb + 2)
            if size < 4 or fb + size > usable:
                break
            holes.append((fb + 4, fb + size))
            s.freeblocks += 1
            nxt = _u16(page, fb)
            if nxt <= fb:
                break
            fb, steps = nxt, steps + 1
        slack = b"".join(page[a:e] for a, e in holes)
        if slack.strip(b"\x00"):
            s.slack_pages += 1
            s.slack_bytes += len(slack) - slack.count(0)
            s.deleted += _texts(slack, enc)
        # belegter Platz (ohne Löcher) für den Abgleich „noch vorhanden?“
        live, pos = [], content
        for a, e in sorted(h_ for h_ in holes if h_[0] >= content):
            live.append(page[pos:a])
            pos = max(pos, e)
        live.append(page[pos:usable])
        s.live.update(_texts(b"".join(live), enc))
    return s


# --- SQL ---------------------------------------------------------------------------------------------------------

def _connect(f: FileInput, ctx: Context, wal: Path | None) -> tuple[sqlite3.Connection, str]:
    """Nur lesend öffnen. Mit WAL-Datei: beide in den Temp-Ordner kopieren (SQLite liest die WAL nur so mit)."""
    if wal is not None and f.size + wal.stat().st_size <= MAX_COPY:
        dst = ctx.new_temp_path("wal-kopie.sqlite")
        shutil.copyfile(f.path, dst)
        shutil.copyfile(wal, Path(str(dst) + "-wal"))
        return sqlite3.connect(f"{dst.as_uri()}?mode=ro", uri=True), "mit WAL-Datei"
    return sqlite3.connect(f"{Path(f.path).absolute().as_uri()}?mode=ro&immutable=1", uri=True), ""


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _fmt_time(unix: float) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(unix))
    except (OverflowError, OSError, ValueError):
        return ""


def _sql_part(r: AnalyzerResult, f: FileInput, ctx: Context, wal: Path | None, enc: int) -> set[str]:
    """Schema, Tabellen, Programm, Inhaltssuche, BLOB-Dateien. Gibt die Tabellennamen (klein) zurück."""
    try:
        con, note = _connect(f, ctx, wal)
    except (sqlite3.Error, OSError) as e:
        r.add(G_DB, "Hinweis", f"Datenbank nicht zu öffnen: {e}")
        return set()
    deadline = time.monotonic() + TIME_BUDGET
    con.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 20000)
    con.text_factory = lambda b: b.decode("utf-8", "replace")
    names: set[str] = set()
    try:
        try:
            master = con.execute("SELECT type, name, tbl_name, sql FROM sqlite_master").fetchall()
        except sqlite3.Error as e:
            r.add(G_DB, "Hinweis", f"Schema nicht lesbar: {e}")
            return set()
        if note:
            r.add(G_TAB, "Stand", "einschließlich der Änderungen aus der WAL-Datei")
        tables = [(n, s or "") for t, n, _, s in master if t == "table"]
        names = {n.lower() for n, _ in tables}
        views = [n for t, n, _, _ in master if t == "view"]
        triggers = [n for t, n, _, _ in master if t == "trigger"]
        indexes = [n for t, n, _, _ in master if t == "index" and not n.startswith("sqlite_autoindex")]
        r.add(G_DB, "Inhalt", f"{len(tables)} Tabellen, {len(views)} Ansichten, {len(indexes)} Indizes, "
              f"{len(triggers)} Trigger")
        app = _app_of(tables)
        if app:
            r.add(G_DB, "Programm (Vermutung)", app, risk=RISK_INFO, cat=CAT_SOFTWARE,
                  note="erkannt an den Tabellennamen")
        seq: dict[str, int] = {}
        if "sqlite_sequence" in names:
            try:
                seq = {str(n): int(v) for n, v in con.execute("SELECT name, seq FROM sqlite_sequence")}
            except (sqlite3.Error, ValueError, TypeError):
                r.unread(G_TAB, ["sqlite_sequence"])
        _android(r, con, names)
        if app:
            _ranges(r, con, app)
        _tables(r, con, tables, seq)
        if views:
            r.add(G_TAB, "Ansichten (Views)", ", ".join(views[:30]) + (" …" if len(views) > 30 else ""))
        if triggers:
            r.add(G_TAB, "Trigger", ", ".join(triggers[:30]) + (" …" if len(triggers) > 30 else ""))
        _content(r, con, tables, ctx)
        if time.monotonic() > deadline:
            r.add(G_DB, "Hinweis", "Abfragen nach Zeitlimit abgebrochen (sehr große Datenbank), Angaben unvollständig")
    finally:
        con.close()
    return names


def _android(r: AnalyzerResult, con: sqlite3.Connection, names: set[str]) -> None:
    if "android_metadata" not in names:
        return
    try:
        row = con.execute("SELECT locale FROM android_metadata LIMIT 1").fetchone()
    except sqlite3.Error:
        r.unread(G_DB, ["android_metadata"])
        return
    if row and row[0]:
        r.add(G_DB, "Gebietsschema (Android)", str(row[0]), risk=RISK_INFO,
              note="Sprache und Land des Geräts, auf dem die Datenbank angelegt wurde")


def _ranges(r: AnalyzerResult, con: sqlite3.Connection, app: str) -> None:
    for prefix, sql, conv, label in _RANGES:
        if not app.startswith(prefix):
            continue
        try:
            lo, hi, n = con.execute(sql).fetchone()
        except sqlite3.Error:  # diese Fassung des Programms hat andere Spalten; die Tabelle steht trotzdem in der Liste
            continue
        if not n:
            continue
        a, e = (_fmt_time(conv(float(v))) if isinstance(v, (int, float)) and v else "" for v in (lo, hi))
        span = f" vom {a} bis {e}" if a and e else ""
        r.add(G_CONTENT, label, f"{n} Einträge{span}", risk=RISK_WARN, cat=CAT_TIME,
              note="Zeitraum der Nutzung")


def _tables(r: AnalyzerResult, con: sqlite3.Connection, tables: list[tuple[str, str]], seq: dict[str, int]) -> None:
    gaps: list[str] = []
    for name, sql in tables[:MAX_TABLES]:
        cols: list[str] = []
        try:
            cols = [str(c[1]) for c in con.execute(f"PRAGMA table_info({_q(name)})")]
        except sqlite3.Error:  # ohne Spaltennamen; „Zeilen nicht zählbar“ steht gleich dabei
            pass
        virtual = sql.upper().startswith("CREATE VIRTUAL")
        rowid = not virtual and "WITHOUT ROWID" not in sql.upper()
        count: int | None = None
        top: int | None = None
        try:
            if rowid:
                count, top = con.execute(f"SELECT count(*), max(rowid) FROM {_q(name)}").fetchone()
            else:
                count = con.execute(f"SELECT count(*) FROM {_q(name)}").fetchone()[0]
        except sqlite3.Error:  # wird unten „Zeilen nicht zählbar“
            pass
        parts = [f"{count} Datenzeilen" if count is not None else "Zeilen nicht zählbar"]
        if virtual:
            m = re.search(r"USING\s+(\w+)", sql, re.I)
            parts.append(f"virtuell ({m.group(1)})" if m else "virtuell")
        if cols:
            parts.append("Spalten: " + ", ".join(cols[:14]) + (f" … ({len(cols)})" if len(cols) > 14 else ""))
        r.add(G_TAB, name, " · ".join(parts))
        highest = max(seq.get(name, 0), top or 0)
        if count is not None and highest > count:
            gaps.append(f"{name}: {highest - count}")
    if len(tables) > MAX_TABLES:
        r.add(G_TAB, "Weitere Tabellen", f"{len(tables) - MAX_TABLES} nicht einzeln aufgeführt")
    if gaps:
        r.add(G_DEL, "Lücken in der Nummerierung", ", ".join(gaps[:20]) + (" …" if len(gaps) > 20 else ""),
              risk=RISK_INFO, cat=CAT_HIDDEN,
              note="höchste vergebene Zeilennummer minus vorhandene Zeilen: so viele Einträge wurden mindestens "
                   "gelöscht, ersetzt oder übersprungen")


def _content(r: AnalyzerResult, con: sqlite3.Connection, tables: list[tuple[str, str]], ctx: Context) -> None:
    """Stichprobe je Tabelle: E-Mail-Adressen, Pfade mit Benutzername, Internetadressen, Dateien in BLOBs."""
    emails: dict[str, str] = {}
    users: dict[str, str] = {}
    domains: dict[str, int] = {}
    blobs = 0
    broken: list[str] = []
    lim = ctx.options.limits
    for name, sql in tables[:MAX_TABLES]:
        if sql.upper().startswith("CREATE VIRTUAL"):
            continue
        try:
            cur = con.execute(f"SELECT * FROM {_q(name)} LIMIT {MAX_SAMPLE_ROWS}")
            cols = [d[0] for d in cur.description or []]
            rows = cur.fetchall()
        except sqlite3.Error as e:
            if "interrupted" not in str(e):  # Zeitlimit: meldet der Aufrufer
                broken.append(name)
            continue
        for i, row in enumerate(rows):
            for col, v in zip(cols, row, strict=False):
                if isinstance(v, str):
                    for m in EMAIL_RE.findall(v[:4000]):
                        emails.setdefault(m.lower(), name)
                    u = user_of_path(v[:1000])
                    if u and u not in users:
                        users[u] = v[:200]
                    for d in _URL_RE.findall(v[:4000]):
                        domains[d.lower()] = domains.get(d.lower(), 0) + 1
                elif isinstance(v, bytes) and blobs < MAX_BLOBS and len(v) >= 64:
                    ext = next((e for magic, e in _BLOB_MAGIC if v.startswith(magic)), "")
                    if not ext or len(v) > lim.max_child_size or \
                            ctx.extracted_total + len(v) > lim.max_total_extracted:
                        continue
                    dst = ctx.new_temp_path(f"{name}.{col}.{i + 1}.{ext}")
                    dst.write_bytes(v)
                    ctx.extracted_total += len(v)
                    r.children.append(EmbeddedItem(f"{name}.{col} (Zeile {i + 1}).{ext}", "SQLite-BLOB", len(v),
                                                   path=dst))
                    blobs += 1
    r.unread(G_CONTENT, broken)
    for mail, table in list(emails.items())[:20]:
        r.add(G_CONTENT, "E-Mail-Adresse", mail, risk=RISK_WARN, cat=CAT_PERSON, note=f"in Tabelle {table}")
    if len(emails) > 20:
        r.add(G_CONTENT, "Weitere E-Mail-Adressen", str(len(emails) - 20), risk=RISK_WARN, cat=CAT_PERSON)
    for path in list(users.values())[:5]:
        add_path(r, G_CONTENT, "Pfad mit Benutzername", path)
    if domains:
        top = sorted(domains.items(), key=lambda kv: -kv[1])[:8]
        r.add(G_CONTENT, "Internetadressen", f"{sum(domains.values())} in der Stichprobe, {len(domains)} Domains; "
              f"häufig: " + ", ".join(f"{d} ({n})" for d, n in top), risk=RISK_INFO,
              note=f"aus höchstens {MAX_SAMPLE_ROWS} Datenzeilen je Tabelle")
    if blobs:
        r.add(G_CONTENT, "Dateien in BLOB-Spalten", f"{blobs} herausgelöst (Bilder, plists, PDFs …)",
              note="werden unten als eingebettete Dateien untersucht")


# --- Ausgabe der gelöschten Reste -----------------------------------------------------------------------------------

def _report_texts(r: AnalyzerResult, group: str, texts: list[str], live: set[str], label: str, note: str) -> int:
    """Texte ausgeben, die nicht auch im belegten Teil stehen. Gibt die Anzahl zurück."""
    seen: set[str] = set()
    out: list[str] = []
    for t in texts:
        if t.strip() in live:
            continue
        t = _clean(t)
        if not t or t in live or t in seen:
            continue
        seen.add(t)
        out.append(t)
    for i, t in enumerate(out[:MAX_FRAGMENTS]):
        r.add(group, label, t[:160] + ("…" if len(t) > 160 else ""), risk=RISK_WARN, cat=CAT_HIDDEN,
              note=note if i == 0 else "")
    if len(out) > MAX_FRAGMENTS:
        r.add(group, f"{label}: weitere", f"{len(out) - MAX_FRAGMENTS} nicht angezeigt", cat=CAT_HIDDEN)
    mails = sorted({m.lower() for m in EMAIL_RE.findall("\n".join(out))})
    for m in mails[:10]:
        r.add(group, "E-Mail-Adresse in den Resten", m, risk=RISK_WARN, cat=CAT_PERSON)
    return len(out)


def _scan_part(r: AnalyzerResult, f: FileInput, h: Header) -> Scan:
    s = scan_pages(f.data, h, f.size if f.size <= 1 << 31 else 1 << 31)
    r.add(G_DEL, "Freie Seiten (Freelist)",
          f"{len(s.free_pages)} von {h.pages_file}" + (f", davon {s.free_with_data} mit altem Inhalt"
                                                         if s.free_pages else ""),
          risk=RISK_INFO if s.free_with_data else "",
          note="Seiten gelöschter Daten, die SQLite zur Wiederverwendung aufhebt; ihr alter Inhalt bleibt stehen")
    if h.freelist_count != len(s.free_pages) and h.freelist_trunk:
        r.add(G_DEL, "Hinweis", f"Kopf nennt {h.freelist_count} freie Seiten, gefunden {len(s.free_pages)}")
    r.add(G_DEL, "Freier Platz in Datenseiten", f"{fmt.size(s.slack_bytes)} "
          f"nicht leer, in {s.slack_pages} von {s.btree_pages} Seiten ({s.freeblocks} freie Blöcke)",
          risk=RISK_INFO if s.slack_pages else "",
          note="Platz gelöschter oder verschobener Einträge innerhalb der Seiten")
    n = _report_texts(r, G_DEL, s.deleted, s.live, "Gelöschter Text",
                      "steht nur im freien Platz, nicht in den vorhandenen Einträgen: Rest eines gelöschten oder "
                      "geänderten Eintrags")
    if n:
        r.warnings.append(f"SQLite: {n} Textreste gelöschter Einträge noch lesbar")
    if s.truncated:
        r.add(G_DEL, "Hinweis", "nur der Anfang der Datei wurde durchsucht (Größenlimit)")
    return s


# --- WAL und Journal ---------------------------------------------------------------------------------------------

def _wal_checksum(data: bytes, s0: int, s1: int, big: bool) -> tuple[int, int]:
    words = struct.unpack((">" if big else "<") + f"{len(data) // 4}I", data)
    for i in range(0, len(words), 2):
        s0 = (s0 + words[i] + s1) & 0xFFFFFFFF
        s1 = (s1 + words[i + 1] + s0) & 0xFFFFFFFF
    return s0, s1


def analyze_wal(r: AnalyzerResult, b: Any, size: int, enc: int, live: set[str], *, beside: bool) -> None:
    """WAL-Datei: Kopf, Frames (gültig, übernommen, aus früheren Durchläufen), Texte, die nur hier stehen."""
    g = G_WAL
    if size < 32 or bytes(b[:4]) not in WAL_MAGIC:
        r.add(g, "Hinweis", "leer oder ohne gültigen Kopf (nach dem letzten Übernehmen zurückgesetzt)")
        return
    big = bytes(b[:4]) == WAL_MAGIC[1]
    ver, ps, ckpt, salt1, salt2 = struct.unpack_from(">IIIII", b, 4)
    if ps not in [1 << i for i in range(9, 17)]:
        r.add(g, "Hinweis", f"ungültige Seitengröße {ps}")
        return
    r.add(g, "Format", f"Version {ver}, Seitengröße {ps} B, Prüfsummen {'Big' if big else 'Little'} Endian")
    r.add(g, "Übernahme-Zähler (Checkpoint)", str(ckpt),
          note="wie oft die WAL-Datei schon in die Hauptdatei übernommen und neu begonnen wurde")
    s0, s1 = _wal_checksum(bytes(b[:24]), 0, 0, big)
    frames = (size - 32) // (24 + ps)
    valid = commits = valid_upto = old = 0
    pages: set[int] = set()
    pending: set[int] = set()  # Seiten der laufenden, noch nicht abgeschlossenen Änderung
    texts_cur: list[str] = []
    texts_pending: list[str] = []
    texts_old: list[str] = []
    chain_ok = (s0, s1) == struct.unpack_from(">II", b, 24)
    for i in range(frames):
        off = 32 + i * (24 + ps)
        pg, dbsize, fs1, fs2, c0, c1 = struct.unpack_from(">IIIIII", b, off)
        page = bytes(b[off + 24:off + 24 + ps])
        if (fs1, fs2) != (salt1, salt2):
            old += 1
            texts_old += _texts(page, enc)
            continue
        if chain_ok:
            s0, s1 = _wal_checksum(bytes(b[off:off + 8]), s0, s1, big)
            s0, s1 = _wal_checksum(page, s0, s1, big)
            if (s0, s1) != (c0, c1):
                chain_ok = False
        if not chain_ok:
            old += 1
            texts_old += _texts(page, enc)
            continue
        valid += 1
        pending.add(pg)
        texts_pending += _texts(page, enc)
        if dbsize:  # Commit-Frame: alles seit dem letzten Commit gilt
            commits += 1
            valid_upto = valid
            pages |= pending
            texts_cur += texts_pending
            pending, texts_pending = set(), []
    r.add(g, "Frames", f"{frames} insgesamt, {valid_upto} gültig in {commits} abgeschlossenen Änderungen "
          f"({len(pages)} verschiedene Seiten)", risk=RISK_INFO if valid_upto else "")
    if valid > valid_upto:
        r.add(g, "Nicht abgeschlossen", f"{valid - valid_upto} Frames einer abgebrochenen Änderung",
              risk=RISK_INFO, cat=CAT_HIDDEN,
              note="das Programm hat die Änderung nicht beendet (Absturz, Abbruch); SQLite ignoriert sie, die Daten "
                   "stehen aber in der Datei")
    if old:
        r.add(g, "Frames aus früheren Durchläufen", str(old), risk=RISK_INFO, cat=CAT_HIDDEN,
              note="nach dem Übernehmen nicht gelöscht, sondern nur überschrieben: enthalten ältere Fassungen")
    if beside and valid_upto:
        r.warnings.append("SQLite: Änderungen in der WAL-Datei sind noch nicht in die Hauptdatei übernommen")
    where = "nicht in der Hauptdatei" if beside or live else "in der WAL-Datei"
    _report_texts(r, g, texts_cur, live, "Text in der WAL-Datei",
                  f"steht {where}: neue Daten oder ältere Fassung eines Eintrags")
    _report_texts(r, g, texts_pending, live | set(texts_cur), "Text aus abgebrochener Änderung",
                  "gehört zu keiner abgeschlossenen Änderung, steht aber noch in der WAL-Datei")
    _report_texts(r, g, texts_old, live | set(texts_cur) | set(texts_pending), "Text aus früherem Durchlauf",
                  "Rest aus einer früheren, schon übernommenen Fassung der WAL-Datei")


def analyze_journal(r: AnalyzerResult, b: Any, size: int, enc: int, live: set[str], *, beside: bool) -> None:
    """Rollback-Journal: Kopf und alte Seiteninhalte (Stand vor der letzten Änderung)."""
    g = G_JOURNAL
    data = bytes(b[:size])
    if data[:8] == JOURNAL_MAGIC and size >= 28:
        n, nonce, init, sector, ps = struct.unpack_from(">iIIII", data, 8)
        r.add(g, "Kopf", f"{'unbekannt viele' if n == -1 else n} Seiten gesichert, Datenbankgröße vorher {init} "
              f"Seiten, Sektorgröße {sector} B, Seitengröße {ps} B")
        if beside:
            r.add(g, "Zustand", "unvollständige Änderung (heißes Journal)", risk=RISK_INFO,
                  note="das Programm wurde während einer Änderung beendet; SQLite stellt beim nächsten Öffnen "
                       "den alten Stand wieder her")
    elif not data.strip(b"\x00"):
        r.add(g, "Hinweis", "leer (abgeschlossene Änderung, Journal-Modus TRUNCATE oder PERSIST ohne alte Seiten)")
        return
    else:
        r.add(g, "Kopf", "gelöscht (Journal-Modus PERSIST oder TRUNCATE)",
              note="die Änderung ist abgeschlossen, die alten Seiten stehen aber noch in der Datei")
    k = _report_texts(r, g, _texts(data, enc), live, "Text aus alter Fassung",
                      "Inhalt einer Seite vor der letzten Änderung (kann Gelöschtes enthalten)")
    if k:
        r.warnings.append(f"SQLite: {k} Textreste im Rollback-Journal")


def analyze_shm(r: AnalyzerResult, b: Any, size: int) -> None:
    """WAL-Index (``-shm``): Verwaltungsdaten der WAL-Datei, ohne Inhalte. Zahlen in der Byte-Reihenfolge des Rechners."""
    g = G_SHM
    data = bytes(b[:136])
    if len(data) < 136 or not data.strip(b"\x00"):
        r.add(g, "Hinweis", "leer (WAL-Index nicht angelegt oder zurückgesetzt)")
        return
    order = "<" if data[:4] == b"\x18\xe2\x2d\x00" else ">"
    ver, _, change, init, big_ck, szpage, mxframe, npage = struct.unpack_from(order + "IIIBBHII", data, 0)
    backfill = struct.unpack_from(order + "I", data, 96)[0]
    if ver != 3007000:
        r.add(g, "Hinweis", f"unbekannte Version {ver}")
        return
    ps = 65536 if szpage == 1 else szpage
    r.add(g, "Format", f"Version {ver}, Seitengröße {ps} B, Byte-Reihenfolge "
          f"{'Little' if order == '<' else 'Big'} Endian" + ("" if init else ", nicht initialisiert"),
          note="Byte-Reihenfolge des Rechners, der die Datenbank zuletzt geöffnet hatte")
    r.add(g, "Frames in der WAL-Datei", f"{mxframe} gültig, davon {backfill} schon in die Hauptdatei übernommen",
          risk=RISK_INFO if mxframe > backfill else "",
          note="Stand beim letzten Zugriff; die Seiteninhalte selbst stehen nur in der WAL-Datei")
    r.add(g, "Datenbankgröße laut Index", f"{npage} Seiten")
    r.add(g, "Änderungszähler (Index)", str(change))


def _sidecar(f: FileInput, suffix: str) -> Path | None:
    if not f.is_top:
        return None
    p = Path(str(f.path) + suffix)
    try:
        return p if p.is_file() else None
    except OSError:
        return None


# --- Analyzer ----------------------------------------------------------------------------------------------------

class SqliteDetails:
    """SQLite: Kopf, Schema, Programm, Inhalte, gelöschte Reste, Begleitdateien."""

    name = "SQLite"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "sqlite" and f.size > 0

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        if f.size < 100:
            r.add(G_DB, "Hinweis", "kürzer als der 100-Byte-Kopf einer SQLite-Datenbank – abgeschnitten?")
            return r
        h = Header(f.data, f.size)
        if not h.ok:
            r.add(G_DB, "Hinweis", f"ungültige Seitengröße {h.page_size}")
            return r
        r.add(G_DB, "Seiten", f"{h.pages_file} × {h.page_size} B" +
              (f" (Kopf nennt {h.pages_header})" if h.pages_header and h.pages_header != h.pages_file else ""))
        if f.size % h.page_size or (h.valid_for == h.change_counter and h.pages_header > h.pages_file):
            r.add(G_DB, "Hinweis", "Datei kürzer als laut Kopf bzw. keine ganze Zahl von Seiten – abgeschnitten?")
        r.add(G_DB, "Textkodierung", _ENC.get(h.encoding, f"unbekannt ({h.encoding})"))
        r.add(G_DB, "Journal-Modus", "WAL (Änderungen zuerst in die Datei „-wal“)" if h.write_ver == 2
              else "Rollback-Journal (klassisch)")
        if h.sqlite_version:
            fresh = h.valid_for == h.change_counter
            r.add(G_DB, "Zuletzt geschrieben mit SQLite", _version(h.sqlite_version) + ("" if fresh else
                  " (spätere Änderung durch eine ältere SQLite-Fassung)"), risk=RISK_INFO, cat=CAT_SOFTWARE,
                  note="Fassung der SQLite-Bibliothek im Programm, das die Datei zuletzt verändert hat")
        r.add(G_DB, "Änderungszähler", str(h.change_counter),
              note="wird bei jeder abgeschlossenen Änderung erhöht (im WAL-Modus nur beim Übernehmen)")
        r.add(G_DB, "Schema-Version", f"{h.schema_cookie} (Format {h.schema_format})",
              note="wird bei jeder Änderung an Tabellen oder Indizes erhöht")
        if h.user_version:
            r.add(G_DB, "Benutzer-Version (user_version)", str(h.user_version),
                  note="vom Programm gesetzt, meist dessen Datenbank-Fassung")
        if h.app_id:
            raw = struct.pack(">I", h.app_id)
            asc = raw.decode("ascii") if all(32 <= c < 127 for c in raw) else ""
            r.add(G_DB, "Programm-Kennung (application_id)",
                  _APP_IDS.get(h.app_id, f"0x{h.app_id:08X}" + (f" („{asc}“)" if asc else "")), cat=CAT_SOFTWARE)
        if h.autovacuum:
            r.add(G_DB, "Auto-Vacuum", "inkrementell" if h.incremental else "voll",
                  note="freie Seiten werden abgeschnitten; gelöschte Reste bleiben seltener stehen")
        if h.reserved:
            r.add(G_DB, "Reservierte Bytes je Seite", str(h.reserved),
                  note="Platz für Prüfsummen oder Verschlüsselung einer SQLite-Erweiterung")

        wal = _sidecar(f, "-wal")
        journal = _sidecar(f, "-journal")
        shm = _sidecar(f, "-shm")
        side = [n for n, p in (("-wal", wal), ("-journal", journal), ("-shm", shm)) if p]
        if side:
            r.add(G_DB, "Begleitdateien daneben", ", ".join(f.path.name + s for s in side),
                  note="gehören zur Datenbank; wer nur die Hauptdatei weitergibt, gibt diese Daten nicht mit")
        elif h.write_ver == 2 and f.is_top:
            r.add(G_DB, "Hinweis", "WAL-Modus, aber keine Datei „-wal“ daneben: alle Änderungen sind übernommen "
                  "oder die WAL-Datei fehlt")

        _sql_part(r, f, ctx, wal, h.encoding)
        s = _scan_part(r, f, h)
        if wal:
            with open(wal, "rb") as fh:
                analyze_wal(r, fh.read(512 << 20), wal.stat().st_size, h.encoding, s.live, beside=True)
        if journal:
            with open(journal, "rb") as fh:
                data = fh.read(256 << 20)
            analyze_journal(r, data, len(data), h.encoding, s.live, beside=True)
        if shm:
            with open(shm, "rb") as fh:
                analyze_shm(r, fh.read(136), shm.stat().st_size)
        return r


class SqliteSidecar:
    """WAL-Datei, Rollback-Journal oder WAL-Index einzeln untersucht (ohne Hauptdatei)."""

    name = "SQLite-Begleitdatei"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind in ("sqlite_wal", "sqlite_journal", "sqlite_shm")

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        main = Path(re.sub(r"-(wal|journal|shm)$", "", str(f.path))) if f.is_top else None
        enc = 1
        if f.kind.kind == "sqlite_shm":
            if main and main.is_file():
                r.add(G_SHM, "Hauptdatei daneben", main.name)
            analyze_shm(r, f.data, f.size)
            return r
        if main and main.is_file():
            with open(main, "rb") as fh:
                head = fh.read(100)
            if head[:16] == b"SQLite format 3\x00":
                enc = _u32(head, 56) or 1
                r.add(G_WAL if f.kind.kind == "sqlite_wal" else G_JOURNAL, "Hauptdatei daneben", main.name,
                      note="die Hauptdatei selbst hineinziehen, um Tabellen und gelöschte Reste zu sehen")
        if f.kind.kind == "sqlite_wal":
            analyze_wal(r, f.data, f.size, enc, set(), beside=False)
        else:
            analyze_journal(r, f.data, f.size, enc, set(), beside=False)
        return r
