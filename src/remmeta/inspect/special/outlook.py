"""Outlook-Nachrichten `.msg` ([MS-OXMSG]) – eigener Leser auf olefile (extract-msg steht unter GPL).

Eine MSG-Datei ist eine OLE-Verbunddatei mit MAPI-Eigenschaften: Betreff, Absender und Empfänger samt
**Exchange-Adressen** (verraten Organisation und internes Kürzel), Zeiten (erstellt, gesendet, empfangen,
**beantwortet/weitergeleitet am**), Status (gelesen, Entwurf), Konto, Kategorien, Kennzeichnung, bei empfangenen
Nachrichten die vollständigen **Internet-Kopfzeilen** (die wie bei `.eml` ausgewertet werden: Serverweg,
IP-Adresse des Absenders …) und die Anhänge (rekursiv untersucht; eingebettete Nachrichten als eigene `.msg`).
Termine, Kontakte und Aufgaben sind ebenfalls MSG-Dateien mit eigenen (benannten) Eigenschaften.
"""

from __future__ import annotations

import codecs
import datetime as dt
import email
import email.policy
import locale
import re
import struct
import uuid

import olefile

from .. import fmt
from ..base import Context, FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from ..sensitive import CAT_LINK_ID, CAT_PERSON, CAT_TEXT, CAT_TIME
from . import mail
from .docutil import EMAIL_RE, add_child, add_path, user_of_path
from .ole import _PROGID_EXT, parse_compobj
from .olewrite import TooLarge, build_ole

G_MSG = "Outlook-Nachricht (MSG)"
G_RCPT = "Outlook-Nachricht: Empfänger"
G_ATT = "Outlook-Nachricht: Anhänge"
G_ITEM = "Outlook-Nachricht: Termin/Kontakt"
G_MORE = "Outlook-Nachricht: weitere Eigenschaften"
MAX_STREAM = 256 << 20
MAX_LIST = 300

PROPS = "__properties_version1.0"
NAMEID = "__nameid_version1.0"
MSG_CLSID = "00020D0B-0000-0000-C000-000000000046"
_SUBSTG = re.compile(r"^__substg1\.0_([0-9A-Fa-f]{4})([0-9A-Fa-f]{4})(?:-([0-9A-Fa-f]{8}))?$")

# Eigenschaftstypen (PT_…)
PT_SHORT, PT_LONG, PT_DOUBLE, PT_BOOL, PT_I8, PT_STRING8, PT_UNICODE, PT_SYSTIME, PT_BINARY, PT_OBJECT = (
    0x0002, 0x0003, 0x0005, 0x000B, 0x0014, 0x001E, 0x001F, 0x0040, 0x0102, 0x000D)
MV = 0x1000

_PS = {"00020328-0000-0000-C000-000000000046": "PS_MAPI", "00020329-0000-0000-C000-000000000046": "PS_PUBLIC_STRINGS",
       "00062002-0000-0000-C000-000000000046": "Termin", "00062003-0000-0000-C000-000000000046": "Aufgabe",
       "00062004-0000-0000-C000-000000000046": "Adresse", "00062008-0000-0000-C000-000000000046": "Allgemein",
       "0006200A-0000-0000-C000-000000000046": "Journal", "0006200E-0000-0000-C000-000000000046": "Notiz",
       "6ED8DA90-450B-101B-98DA-00AA003F1305": "Besprechung",
       "00020386-0000-0000-C000-000000000046": "Internet-Kopfzeile"}
# benannte Eigenschaften mit fester Nummer: (Satz, Nummer) → (Bezeichnung, personenbezogen?)
_NAMED = {("Termin", 0x8208): ("Ort", True), ("Termin", 0x820D): ("Beginn", False),
          ("Termin", 0x820E): ("Ende", False), ("Termin", 0x8213): ("Dauer (Minuten)", False),
          ("Termin", 0x8215): ("Ganztägig", False), ("Termin", 0x8232): ("Wiederholung", False),
          ("Termin", 0x8234): ("Zeitzone des Termins", False), ("Termin", 0x8238): ("Alle Teilnehmer", True),
          ("Termin", 0x823B): ("Teilnehmer (erforderlich)", True), ("Termin", 0x823C): ("Teilnehmer (optional)", True),
          ("Allgemein", 0x8502): ("Erinnerung am", False), ("Allgemein", 0x8506): ("Als privat markiert", False),
          ("Allgemein", 0x8516): ("Beginn (allgemein)", False), ("Allgemein", 0x8517): ("Ende (allgemein)", False),
          ("Allgemein", 0x8535): ("Abrechnung", True), ("Allgemein", 0x8539): ("Firmen", True),
          ("Allgemein", 0x853A): ("Kontakte", True), ("Allgemein", 0x8580): ("Konto (Name)", True),
          ("Adresse", 0x8005): ("Speichern unter", True), ("Adresse", 0x8080): ("E-Mail 1 (Anzeigename)", True),
          ("Adresse", 0x8083): ("E-Mail 1", True), ("Adresse", 0x8090): ("E-Mail 2 (Anzeigename)", True),
          ("Adresse", 0x8093): ("E-Mail 2", True), ("Adresse", 0x80A3): ("E-Mail 3", True),
          ("Adresse", 0x801A): ("Privatadresse", True), ("Adresse", 0x801B): ("Geschäftsadresse", True),
          ("Adresse", 0x802B): ("Webseite", True), ("Adresse", 0x8062): ("Chat-Adresse", True),
          ("Aufgabe", 0x811C): ("Aufgabe erledigt", False), ("Aufgabe", 0x8104): ("Aufgabe Beginn", False),
          ("Aufgabe", 0x8105): ("Aufgabe fällig", False), ("Aufgabe", 0x811F): ("Aufgabe: Besitzer", True)}
_KNOWN_NAMES = {"Keywords": ("Kategorien", True)}

_CLASSES = [("IPM.Note.SMIME.MultipartSigned", "E-Mail, signiert (S/MIME)"),
            ("IPM.Note.SMIME", "E-Mail, verschlüsselt (S/MIME)"), ("IPM.Note", "E-Mail"),
            ("IPM.Schedule.Meeting.Request", "Besprechungsanfrage"),
            ("IPM.Schedule.Meeting.Resp.Pos", "Zusage zu einer Besprechung"),
            ("IPM.Schedule.Meeting.Resp.Neg", "Absage zu einer Besprechung"),
            ("IPM.Schedule.Meeting.Resp.Tent", "Vorläufige Zusage zu einer Besprechung"),
            ("IPM.Schedule.Meeting.Canceled", "Besprechung abgesagt"), ("IPM.Appointment", "Termin"),
            ("IPM.Contact", "Kontakt"), ("IPM.DistList", "Verteilerliste"), ("IPM.Task", "Aufgabe"),
            ("IPM.StickyNote", "Notiz"), ("IPM.Activity", "Journaleintrag"), ("IPM.Post", "Bereitstellung (Ordner)"),
            ("REPORT.IPM.Note.NDR", "Unzustellbarkeitsbericht"), ("REPORT.IPM.Note.IPNRN", "Lesebestätigung"),
            ("REPORT.IPM.Note.DR", "Zustellbestätigung"), ("IPM", "Outlook-Element")]
_RCPT_TYPE = {0: "Absender", 1: "An", 2: "Kopie an (Cc)", 3: "Blindkopie an (Bcc)"}
_METHOD = {0: "ohne Inhalt", 1: "Datei", 2: "Verweis auf Datei", 3: "Verweis (aufgelöst)", 4: "nur Verweis",
           5: "eingebettete Nachricht", 6: "OLE-Objekt", 7: "Web-Anhang (Cloud-Link)"}
_FLAGS = {0x01: "gelesen", 0x08: "nicht gesendet (Entwurf)", 0x10: "mit Anhängen", 0x20: "vom Besitzer selbst",
          0x100: "Lesebestätigung angefordert"}
_VERB = {102: "beantwortet", 103: "allen geantwortet", 104: "weitergeleitet"}
_SENS = {1: "persönlich", 2: "privat", 3: "vertraulich"}
_IMP = {0: "niedrig", 2: "hoch"}
_FLAG_STATUS = {1: "erledigt", 2: "zur Nachverfolgung gekennzeichnet"}


# --- Lesen -------------------------------------------------------------------------------------------------------

def filetime(v: int) -> dt.datetime | None:
    if v <= 0 or v >= 0x7FFFFFFFFFFFFFFF:
        return None
    try:
        t = dt.datetime(1601, 1, 1, tzinfo=dt.UTC) + dt.timedelta(microseconds=v // 10)
    except OverflowError:
        return None
    return t if 1980 <= t.year <= 2200 else None


def _codec(cp: int | None) -> str:
    name = {65001: "utf-8", 20127: "ascii", 28591: "latin-1", 1200: "utf-16-le"}.get(cp or 0, f"cp{cp}" if cp else "")
    try:
        return codecs.lookup(name).name if name else "cp1252"
    except LookupError:
        return "cp1252"


def _read(ole: olefile.OleFileIO, path: str, limit: int = MAX_STREAM) -> bytes:
    try:
        with ole.openstream(path) as fh:
            return fh.read(limit)
    except (OSError, ValueError, IndexError, struct.error):
        return b""


def read_nameid(ole: olefile.OleFileIO) -> dict[int, tuple[str, str | int]]:
    """Benannte Eigenschaften: Nummer (ab 0x8000) → (Eigenschaftssatz, Name oder Nummer)."""
    guids, entries, strings = (_read(ole, f"{NAMEID}/__substg1.0_000{n}0102", 16 << 20) for n in (2, 3, 4))
    out: dict[int, tuple[str, str | int]] = {}
    for i in range(min(len(entries) // 8, 0x7FFF)):
        nid, idx = struct.unpack_from("<II", entries, i * 8)
        gi = (idx >> 1) & 0x7FFF
        if gi == 1:
            guid = "00020328-0000-0000-C000-000000000046"
        elif gi == 2:
            guid = "00020329-0000-0000-C000-000000000046"
        elif 16 * (gi - 2) <= len(guids) and gi >= 3:
            guid = str(uuid.UUID(bytes_le=guids[16 * (gi - 3):16 * (gi - 2)])).upper()
        else:
            continue
        name: str | int = nid
        if idx & 1:
            if nid + 4 > len(strings):
                continue
            n = struct.unpack_from("<I", strings, nid)[0]
            name = strings[nid + 4:nid + 4 + n].decode("utf-16-le", "replace")
        out[0x8000 + (idx >> 16)] = (_PS.get(guid, guid), name)
    return out


class MapiObject:
    """Eigenschaften einer Nachricht, eines Empfängers oder Anhangs (Ablage ``prefix`` in der MSG-Datei)."""

    def __init__(self, ole: olefile.OleFileIO, streams: list[list[str]], prefix: tuple[str, ...], header: int,
                 codec: str = ""):
        self.ole = ole
        self.prefix = prefix
        self.fixed: dict[int, tuple[int, bytes]] = {}
        self.var: dict[int, tuple[int, str]] = {}
        self.multi: dict[int, tuple[int, list[str]]] = {}
        raw = self._read("/".join(prefix + (PROPS,)), 1 << 20)
        self.raw_len = len(raw)
        self.header = raw[:header]
        for pos in range(header, len(raw) - 15, 16):
            tag = struct.unpack_from("<I", raw, pos)[0]
            self.fixed[tag >> 16] = (tag & 0xFFFF, raw[pos + 8:pos + 16])
        for s in streams:
            if tuple(s[:-1]) != prefix:
                continue
            m = _SUBSTG.match(s[-1])
            if not m:
                continue
            pid, ptype = int(m.group(1), 16), int(m.group(2), 16)
            path = "/".join(s)
            if m.group(3):
                self.multi.setdefault(pid, (ptype, []))[1].append(path)
            elif not ptype & MV:
                self.var[pid] = (ptype, path)
        self.codec = codec or _codec(self.int(0x3FFD) or self.int(0x3FDE))

    def _read(self, path: str, limit: int = MAX_STREAM) -> bytes:
        return _read(self.ole, path, limit)

    def ids(self) -> set[int]:
        return set(self.fixed) | set(self.var) | set(self.multi)

    def int(self, pid: int) -> int | None:
        t, v = self.fixed.get(pid, (0, b""))
        if t in (PT_LONG, PT_SHORT, PT_BOOL) and len(v) >= 4:
            n = struct.unpack_from("<i" if t == PT_LONG else "<H", v)[0]
            return int(bool(n)) if t == PT_BOOL else n
        return None

    def time(self, pid: int) -> dt.datetime | None:
        t, v = self.fixed.get(pid, (0, b""))
        return filetime(struct.unpack_from("<q", v)[0]) if t == PT_SYSTIME and len(v) == 8 else None

    def size(self, pid: int) -> int:
        """Größe eines Datenstroms, ohne ihn zu lesen."""
        if pid not in self.var:
            return 0
        try:
            return self.ole.get_size(self.var[pid][1])
        except (OSError, ValueError, IndexError):
            return 0

    def bytes(self, pid: int, limit: int = MAX_STREAM) -> bytes:
        t, path = self.var.get(pid, (0, ""))
        return self._read(path, limit) if path and t != PT_OBJECT else b""

    def str(self, pid: int) -> str:
        t, path = self.var.get(pid, (0, ""))
        if t not in (PT_UNICODE, PT_STRING8):
            return ""
        raw = self._read(path, 4 << 20)
        s = raw.decode("utf-16-le" if t == PT_UNICODE else self.codec, "replace")
        return s.split("\x00", 1)[0].strip()

    def strings(self, pid: int) -> list[str]:
        t, paths = self.multi.get(pid, (0, []))
        if t & ~MV not in (PT_UNICODE, PT_STRING8):
            return []
        enc = "utf-16-le" if t & ~MV == PT_UNICODE else self.codec
        out = [self._read(p, 1 << 20).decode(enc, "replace").split("\x00", 1)[0] for p in sorted(paths)]
        return [s for s in out if s]

    def value(self, pid: int) -> tuple[str, bool]:
        """Beliebige Eigenschaft als Text (für die Rohliste). Zweiter Wert: ist es ein Zeitpunkt?"""
        if pid in self.multi:
            return "; ".join(self.strings(pid)), False
        if pid in self.var:
            t = self.var[pid][0]
            if t in (PT_UNICODE, PT_STRING8):
                return self.str(pid), False
            return "", False
        t, v = self.fixed.get(pid, (0, b""))
        if t == PT_SYSTIME:
            d = self.time(pid)
            return (mail._utc(d), True) if d else ("", False)
        if t == PT_BOOL:
            return ("ja" if self.int(pid) else "nein"), False
        if t in (PT_LONG, PT_SHORT):
            return str(self.int(pid)), False
        return "", False


# --- Auswertung --------------------------------------------------------------------------------------------------

def _class_label(cls: str) -> str:
    for prefix, label in _CLASSES:
        if cls.upper().startswith(prefix.upper()):
            return label
    return ""


def _addr(name: str, address: str, smtp: str = "") -> str:
    addr = smtp or ("" if address.upper().startswith("/O=") and name else address)  # Exchange-Adresse: eigenes Feld
    if name and addr and addr.lower() != name.lower():
        return f"{name} <{addr}>"
    return name or addr


def _exchange(r: AnalyzerResult, group: str, label: str, address: str) -> None:
    """Exchange-Adresse (/O=…/OU=…/CN=…): verrät Organisation und internes Kürzel."""
    if not address.upper().startswith("/O="):
        return
    org = re.search(r"/O=([^/]+)", address, re.I)
    cn = re.findall(r"/CN=([^/]+)", address, re.I)
    bits = [f"Organisation {org.group(1)}" if org else "", f"Kürzel {cn[-1]}" if cn else ""]
    r.add(group, label + " (Exchange-Adresse)", address[:500], risk=RISK_WARN, cat=CAT_PERSON,
          note="interne Exchange-Adresse: " + ", ".join(b for b in bits if b))


def _person(r: AnalyzerResult, group: str, label: str, value: str, note: str = "") -> None:
    if value:
        r.add(group, label, value[:2000], risk=RISK_WARN, cat=CAT_PERSON, note=note)


def _when(r: AnalyzerResult, group: str, label: str, d: dt.datetime | None, note: str = "") -> None:
    if d:
        r.add(group, label, mail._utc(d), risk=RISK_INFO, cat=CAT_TIME, note=note)


def _message(r: AnalyzerResult, m: MapiObject, has_headers: bool) -> set[int]:
    """Eigenschaften der Nachricht. Gibt die ausgewerteten Nummern zurück (der Rest kommt in die Rohliste)."""
    used = {0x001A, 0x0037, 0x003D, 0x0E1D, 0x0C1A, 0x0C1F, 0x0C1E, 0x5D01, 0x0042, 0x0065, 0x0064, 0x5D02,
            0x0040, 0x0076, 0x0075, 0x5D07, 0x0044, 0x0078, 0x0077, 0x5D08, 0x0E04, 0x0E03, 0x0E02, 0x0050,
            0x0039, 0x0E06, 0x3007, 0x3008, 0x1082, 0x1081, 0x1080, 0x0E07, 0x3FF8, 0x3FFA, 0x0E28, 0x0E29,
            0x0017, 0x0036, 0x0026, 0x0029, 0x0023, 0x1090, 0x1091, 0x1035, 0x1042, 0x1039, 0x0070, 0x0071,
            0x3FF1, 0x3FFD, 0x3FDE, 0x1000, 0x1013, 0x1009, 0x0E1F, 0x007D, 0x0E08, 0x0E1B, 0x3FD9}
    cls = m.str(0x001A)
    if cls:
        r.add(G_MSG, "Art", (_class_label(cls) + f" ({cls})") if _class_label(cls) else cls)
    if not has_headers and (subj := m.str(0x0037)):
        r.add(G_MSG, "Betreff", subj[:1000], risk=RISK_WARN, cat=CAT_TEXT)
    sender = _addr(m.str(0x0C1A), m.str(0x0C1F), m.str(0x5D01))
    _person(r, G_MSG, "Von", sender)
    _exchange(r, G_MSG, "Von", m.str(0x0C1F))
    rep = _addr(m.str(0x0042), m.str(0x0065), m.str(0x5D02))
    if rep and rep != sender:
        _person(r, G_MSG, "Im Auftrag von", rep, "Postfach, in dessen Namen gesendet wurde")
    if m.str(0x0065) != m.str(0x0C1F):
        _exchange(r, G_MSG, "Im Auftrag von", m.str(0x0065))
    for pid, label in ((0x0E04, "An (Anzeige)"), (0x0E03, "Kopie an (Anzeige)"), (0x0E02, "Blindkopie an (Anzeige)"),
                       (0x0050, "Antwort an")):
        _person(r, G_MSG, label, m.str(pid),
                "Blindkopie steht nur in der Kopie des Absenders" if pid == 0x0E02 else "")
    rcv = _addr(m.str(0x0040), m.str(0x0076), m.str(0x5D07))
    _person(r, G_MSG, "Empfangen von (Postfach)", rcv, "Postfach, in dem die Nachricht ankam und gespeichert wurde")
    _exchange(r, G_MSG, "Empfangen von", m.str(0x0076))
    rrep = _addr(m.str(0x0044), m.str(0x0078), m.str(0x5D08))
    if rrep and rrep != rcv:
        _person(r, G_MSG, "Empfangen für", rrep)
    if not has_headers:
        _when(r, G_MSG, "Gesendet", m.time(0x0039), "Zeitpunkt des Absendens laut Outlook")
    _when(r, G_MSG, "Empfangen", m.time(0x0E06), "Ankunft im Postfach")
    _when(r, G_MSG, "Element erstellt", m.time(0x3007),
          "beim Speichern als Datei oft der Zeitpunkt des Herausziehens aus Outlook")
    _when(r, G_MSG, "Zuletzt geändert", m.time(0x3008))
    verb = m.int(0x1081)
    if verb in _VERB:
        t = m.time(0x1082)
        r.add(G_MSG, "Zuletzt " + _VERB[verb], mail._utc(t) if t else "ja", risk=RISK_WARN, cat=CAT_TIME,
              note="verrät, wann der Besitzer auf die Nachricht reagiert hat")
    flags = m.int(0x0E07)
    if flags is not None:
        names = [n for bit, n in _FLAGS.items() if flags & bit]
        if not flags & 0x01:
            names.insert(0, "ungelesen")
        r.add(G_MSG, "Status", ", ".join(names), risk=RISK_INFO if flags & 0x08 else "",
              note="Entwurf: wurde (noch) nicht gesendet" if flags & 0x08 else "")
    _person(r, G_MSG, "Erstellt von", m.str(0x3FF8), "Name des Postfachs, das das Element angelegt hat")
    _person(r, G_MSG, "Zuletzt geändert von", m.str(0x3FFA))
    accounts = []
    for pid in (0x0E28, 0x0E29):  # „Nummer \x01 Adresse \x01 Kontoname“
        parts = [x.strip() for x in m.str(pid).split("\x01") if x.strip()]
        if parts and re.fullmatch(r"[0-9A-Fa-f]{8}", parts[0]):
            parts = parts[1:]
        accounts.append(" | ".join(parts))
    _person(r, G_MSG, "Sendekonto", accounts[0], "Konto in Outlook, über das gesendet wurde bzw. wird")
    if accounts[1] != accounts[0]:
        _person(r, G_MSG, "Nächstes Sendekonto", accounts[1])
    if (v := m.int(0x0017)) in _IMP:
        r.add(G_MSG, "Wichtigkeit", _IMP[v])
    if (v := m.int(0x0036)) in _SENS:
        r.add(G_MSG, "Vertraulichkeit", _SENS[v], risk=RISK_INFO)
    if m.int(0x0029):
        r.add(G_MSG, "Lesebestätigung angefordert", "ja", risk=RISK_INFO)
    if m.int(0x0023):
        r.add(G_MSG, "Zustellbestätigung angefordert", "ja")
    if (v := m.int(0x1090)) in _FLAG_STATUS:
        t = m.time(0x1091)
        r.add(G_MSG, "Kennzeichnung", _FLAG_STATUS[v] + (f" ({mail._utc(t)})" if t else ""), risk=RISK_INFO)
    for pid, label in ((0x1035, "Nachrichten-Kennung"), (0x1042, "Antwort auf")):
        if v := m.str(pid):
            r.add(G_MSG, label, v[:500], risk=RISK_INFO, cat=CAT_LINK_ID)
    if refs := m.str(0x1039).split():
        r.add(G_MSG, "Verweise auf frühere Nachrichten", str(len(refs)), risk=RISK_INFO, cat=CAT_LINK_ID)
    if v := m.str(0x0070):
        r.add(G_MSG, "Verlaufsthema", v[:500], risk=RISK_INFO, cat=CAT_TEXT)
    if t := mail.thread_index_raw(m.bytes(0x0071, 4096)):
        r.add(G_MSG, "Verlauf begonnen", mail._utc(t), risk=RISK_INFO, cat=CAT_TIME,
              note="aus dem Konversationsindex: Zeitpunkt der ersten Nachricht des Verlaufs")
    if (lcid := m.int(0x3FF1)) is not None:
        r.add(G_MSG, "Sprache (Gebietsschema)", f"{locale.windows_locale.get(lcid, '?')} ({lcid})", risk=RISK_INFO,
              note="Spracheinstellung von Outlook bzw. Windows des Absenders")
    cps = [f"{lbl} {v}" for lbl, pid in (("Nachricht", 0x3FFD), ("Internet", 0x3FDE)) if (v := m.int(pid))]
    if cps:
        r.add(G_MSG, "Zeichensatz (Codepage)", ", ".join(cps))
    bodies = [f"{lbl} {fmt.size(n)}" for lbl, pid in (("Text", 0x1000), ("HTML", 0x1013), ("RTF komprimiert", 0x1009))
              if (n := m.size(pid))]
    if bodies:
        r.add(G_MSG, "Inhalt", ", ".join(bodies))
    rtf = m.bytes(0x1009, 16)
    if len(rtf) >= 16:
        raw_size = struct.unpack_from("<I", rtf, 4)[0]
        r.add(G_MSG, "RTF-Text (entpackt)", fmt.size(raw_size) + (" (unkomprimiert)" if rtf[8:12] == b"MELA" else ""),
              note="Outlooks Formatierung; bei HTML-Mails eingekapseltes HTML")
    html = m.bytes(0x1013) or m.str(0x1013).encode()
    _html_checks(r, html)
    if (n := m.int(0x0E08)) is not None:
        r.add(G_MSG, "Größe im Postfach", fmt.size(n))
    return used


def _html_checks(r: AnalyzerResult, html: bytes) -> None:
    remote = list(dict.fromkeys(x.group(1).decode("ascii", "replace") for x in mail._REMOTE_IMG.finditer(html)))
    if remote:
        r.add(G_MSG, "Bilder aus dem Netz", f"{len(remote)} (z. B. {remote[0][:200]})", risk=RISK_INFO,
              cat=CAT_LINK_ID, note="beim Öffnen lädt das Mail-Programm sie nach; der Absender erfährt so, wann "
                                    "und von wo geöffnet wurde")
    if pixels := len(mail._PIXEL.findall(html)):
        r.add(G_MSG, "Zählpixel", str(pixels), risk=RISK_WARN, cat=CAT_LINK_ID,
              note="1×1-Bild zum Nachverfolgen, ob und wann die Nachricht geöffnet wurde")
        r.warnings.append("E-Mail enthält Zählpixel (Lesebestätigung ohne Nachfrage)")


def _recipients(r: AnalyzerResult, ole: olefile.OleFileIO, streams: list[list[str]], prefix: tuple[str, ...],
                codec: str) -> None:
    tops = sorted({tuple(s[:len(prefix) + 1]) for s in streams
                   if len(s) > len(prefix) + 1 and tuple(s[:len(prefix)]) == prefix
                   and s[len(prefix)].startswith("__recip_version1.0_")})
    for i, top in enumerate(tops[:MAX_LIST], 1):
        rc = MapiObject(ole, streams, top, 8, codec)
        kind = _RCPT_TYPE.get(rc.int(0x0C15) or 0, "Empfänger")
        addr = rc.str(0x39FE) or rc.str(0x3003)
        value = _addr(rc.str(0x3001) or rc.str(0x5FF6), addr)
        if rc.str(0x3002) and rc.str(0x3002).upper() != "SMTP":
            value += f" [{rc.str(0x3002)}]"
        _person(r, G_RCPT, f"{kind} ({i})", value,
                "Blindkopie: steht nur in der Kopie des Absenders" if kind.startswith("Blind") else "")
        _exchange(r, G_RCPT, f"{kind} ({i})", rc.str(0x3003))
    if len(tops) > MAX_LIST:
        r.add(G_RCPT, "Weitere Empfänger", str(len(tops) - MAX_LIST))


def _named(r: AnalyzerResult, m: MapiObject, names: dict[int, tuple[str, str | int]]) -> set[int]:
    used: set[int] = set()
    for pid in sorted(i for i in m.ids() if i >= 0x8000):
        if pid not in names:
            continue
        pset, name = names[pid]
        known = _NAMED.get((pset, name)) if isinstance(name, int) else _KNOWN_NAMES.get(name)
        if not known:
            continue
        used.add(pid)
        label, personal = known
        value, is_time = m.value(pid)
        if not value or value in ("nein", "0"):
            continue
        group = G_MSG if label in ("Kategorien", "Konto (Name)") else G_ITEM
        if is_time:
            r.add(group, label, value, risk=RISK_INFO, cat=CAT_TIME)
        elif personal:
            r.add(group, label, value[:2000], risk=RISK_WARN, cat=CAT_PERSON if "@" in value or label != "Ort"
                  else CAT_TEXT)
        else:
            r.add(group, label, value[:2000])
    return used


# Kontakt (IPM.Contact): Standard-Eigenschaften (PR_*) → Beschriftung; Zeitwerte werden als Datum gezeigt
_CONTACT = {0x3A45: "Anrede", 0x3A06: "Vorname", 0x3A44: "Zweiter Vorname", 0x3A11: "Nachname",
            0x3A0A: "Initialen", 0x3A4F: "Spitzname", 0x3A16: "Firma", 0x3A17: "Position", 0x3A18: "Abteilung",
            0x3A19: "Büro", 0x3A4E: "Vorgesetzte(r)", 0x3A30: "Assistent(in)", 0x3A48: "Ehepartner(in)",
            0x3A08: "Telefon geschäftlich", 0x3A09: "Telefon privat", 0x3A1C: "Mobiltelefon",
            0x3A24: "Fax geschäftlich", 0x3A29: "Straße (geschäftlich)", 0x3A27: "Ort (geschäftlich)",
            0x3A28: "Bundesland (geschäftlich)", 0x3A2A: "Postleitzahl (geschäftlich)", 0x3A26: "Land (geschäftlich)",
            0x3A5D: "Straße (privat)", 0x3A59: "Ort (privat)", 0x3A5C: "Bundesland (privat)",
            0x3A5B: "Postleitzahl (privat)", 0x3A5A: "Land (privat)", 0x3A51: "Webseite geschäftlich",
            0x3A50: "Webseite privat", 0x3A42: "Geburtstag", 0x3A41: "Hochzeitstag"}


def _contact(r: AnalyzerResult, m: MapiObject) -> set[int]:
    used: set[int] = set()
    for pid, label in _CONTACT.items():
        if pid not in m.ids():
            continue
        used.add(pid)
        value, is_time = m.value(pid)
        if not value:
            continue
        if is_time:
            r.add(G_ITEM, label, value.removesuffix(" 00:00:00 UTC"), risk=RISK_WARN, cat=CAT_PERSON)
        else:
            r.add(G_ITEM, label, value[:500], risk=RISK_WARN, cat=CAT_PERSON)
    if "IPM.CONTACT" in m.str(0x001A).upper() and (name := m.str(0x3001)):
        used.add(0x3001)
        r.add(G_ITEM, "Name", name[:500], risk=RISK_WARN, cat=CAT_PERSON)
    return used


def _integrity(r: AnalyzerResult, m: MapiObject, raw_len: int, header: int) -> None:
    """Fehlende Datenströme und zu große Größenangaben (beschädigte oder unvollständig geschriebene MSG)."""
    missing = [pid for pid, (t, _) in m.fixed.items()
               if t in (PT_UNICODE, PT_STRING8, PT_BINARY) and pid not in m.var]
    short = []
    for pid, (t, path) in m.var.items():
        declared = struct.unpack_from("<I", m.fixed.get(pid, (0, b"\0" * 8))[1], 0)[0] if pid in m.fixed else 0
        if t in (PT_UNICODE, PT_STRING8, PT_BINARY) and declared > m.size(pid) > -1 and m.fixed.get(pid, (0,))[0] == t:
            short.append(pid)
    odd = raw_len > header and (raw_len - header) % 16
    if missing or short or odd:
        bits = []
        if missing:
            bits.append(f"{len(missing)} Eigenschaft(en) ohne Datenstrom (z. B. 0x{missing[0]:04X})")
        if short:
            bits.append(f"{len(short)} Datenstrom/-ströme kürzer als angegeben (z. B. 0x{short[0]:04X})")
        if odd:
            bits.append("Eigenschaften-Liste endet mitten in einem Eintrag")
        r.add(G_MSG, "Hinweis", "MSG unvollständig oder beschädigt: " + "; ".join(bits))


def _rest(r: AnalyzerResult, m: MapiObject, names: dict[int, tuple[str, str | int]], used: set[int]) -> None:
    """Übrige Text- und Zeit-Eigenschaften roh (benannte mit Namen)."""
    shown = 0
    for pid in sorted(m.ids() - used):
        if shown >= 150:
            r.add(G_MORE, "…", "weitere nicht aufgeführt")
            break
        value, is_time = m.value(pid)
        if not value or (pid not in m.var and pid not in m.multi and not is_time):
            continue  # Zahlen und Ja/Nein ohne Namen sagen wenig
        if pid >= 0x8000 and pid in names:
            pset, name = names[pid]
            label = name if isinstance(name, str) else f"{pset} 0x{name:04X}"
        else:
            label = f"Eigenschaft 0x{pid:04X}"
        shown += 1
        if is_time:
            r.add(G_MORE, label, value, risk=RISK_INFO, cat=CAT_TIME)
        elif EMAIL_RE.search(value):
            _person(r, G_MORE, label, value[:1000])
        elif user_of_path(value):
            add_path(r, G_MORE, label, value[:1000])
        else:
            r.add(G_MORE, label, value[:1000], risk=RISK_INFO if pid >= 0x8000 else "")


def _attachments(f: FileInput, ctx: Context, r: AnalyzerResult, ole: olefile.OleFileIO, streams: list[list[str]],
                 prefix: tuple[str, ...], codec: str, signed: bool) -> None:
    tops = sorted({tuple(s[:len(prefix) + 1]) for s in streams
                   if len(s) > len(prefix) + 1 and tuple(s[:len(prefix)]) == prefix
                   and s[len(prefix)].startswith("__attach_version1.0_")})
    used_names: dict[str, int] = {}
    for i, top in enumerate(tops[:MAX_LIST], 1):
        a = MapiObject(ole, streams, top, 8, codec)
        name = a.str(0x3707) or a.str(0x3704) or a.str(0x3001)
        method = a.int(0x3705) or 0
        mime = a.str(0x370E)
        size = a.size(0x3701) or (a.int(0x0E20) or 0)
        bits = [_METHOD.get(method, f"Methode {method}")] + ([fmt.size(size)] if size else [])
        if mime:
            bits.append(mime)
        if a.str(0x3712):
            bits.append("eingebettet (Content-ID)")
        if a.int(0x7FFE):
            bits.append("verborgen")
        r.add(G_ATT, f"Anhang {i}" + (f": {name}" if name else ""), ", ".join(bits),
              risk=RISK_WARN if name else "", cat=CAT_TEXT if name else "")
        for pid, label in ((0x370D, "Pfad"), (0x3708, "Pfad (kurz)")):
            if (p := a.str(pid)) and ("\\" in p or "/" in p):
                add_path(r, G_ATT, f"Anhang {i}: {label}", p, "Pfad der angehängten Datei auf dem Rechner des Absenders")
                break
        _when(r, G_ATT, f"Anhang {i}: erstellt", a.time(0x3007), "Zeitpunkt des Anhängens bzw. Dateizeit")
        _when(r, G_ATT, f"Anhang {i}: geändert", a.time(0x3008))
        if mime.lower() == "multipart/signed" or (signed and name.lower() == "smime.p7m"):
            child = "signierte Nachricht.eml"
        else:
            child = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", name)[:120] or f"anhang{i}.bin"
        used_names[child] = used_names.get(child, 0) + 1
        if used_names[child] > 1:
            stem, dot, ext = child.rpartition(".")
            child = f"{stem} ({used_names[child]}).{ext}" if dot else f"{child} ({used_names[child]})"
        sub = top + ("__substg1.0_3701000D",)
        if method == 5:
            _embedded_msg(f, ctx, r, ole, streams, sub, child, i)
        elif method == 6 and any(tuple(s[:len(sub)]) == sub for s in streams):
            _embedded_ole(f, ctx, r, ole, streams, sub, child, i)
        elif size:
            add_child(f, ctx, r.children, child, a.bytes(0x3701, ctx.options.limits.max_child_size + 1),
                      "Outlook-Anhang", note="verborgen" if a.int(0x7FFE) else "")
    if len(tops) > MAX_LIST:
        r.add(G_ATT, "Weitere Anhänge", str(len(tops) - MAX_LIST))


def _collect(ole: olefile.OleFileIO, streams: list[list[str]], sub: tuple[str, ...]) -> dict[str, bytes]:
    return {"/".join(s[len(sub):]): _read(ole, "/".join(s)) for s in streams
            if tuple(s[:len(sub)]) == sub and len(s) > len(sub)}


def _embedded_msg(f: FileInput, ctx: Context, r: AnalyzerResult, ole: olefile.OleFileIO, streams: list[list[str]],
                  sub: tuple[str, ...], name: str, i: int) -> None:
    """Eingebettete Nachricht als eigenständige .msg herauslösen (Kopf auf 32 Bytes, Namenstabelle der Hülle)."""
    data = _collect(ole, streams, sub)
    if PROPS not in data:
        return
    data[PROPS] = data[PROPS][:24] + b"\x00" * 8 + data[PROPS][24:]
    for s in streams:
        if s[0] == NAMEID and len(s) == 2:
            data["/".join(s)] = _read(ole, "/".join(s))
    try:
        raw = build_ole(data, {"": MSG_CLSID})
    except TooLarge:
        r.add(G_ATT, f"Anhang {i}", "eingebettete Nachricht zu groß zum Herauslösen")
        return
    stem = name.rsplit(".", 1)[0] if name.lower().endswith(".msg") else name
    add_child(f, ctx, r.children, f"{stem or 'nachricht'}.msg", raw, "Outlook-Anhang (eingebettete Nachricht)")


def _embedded_ole(f: FileInput, ctx: Context, r: AnalyzerResult, ole: olefile.OleFileIO, streams: list[list[str]],
                  sub: tuple[str, ...], name: str, i: int) -> None:
    data = _collect(ole, streams, sub)
    clsids = {"": ole.getclsid("/".join(sub))}
    user, prog = parse_compobj(data.get("\x01CompObj", b""))
    try:
        raw = build_ole(data, clsids)
    except TooLarge:
        r.add(G_ATT, f"Anhang {i}", f"{user or prog or 'OLE-Objekt'}: zu groß zum Herauslösen")
        return
    stem = name.rsplit(".", 1)[0] if "." in name else name
    add_child(f, ctx, r.children, f"{stem or 'objekt'}.{_PROGID_EXT.get(prog, 'ole')}", raw,
              "Outlook-Anhang (OLE-Objekt)", note=user)


class MsgDetails:
    name = "Outlook-Nachricht (MSG)"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "ole" and f.size >= 512

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        try:
            ole = olefile.OleFileIO(str(f.path))
        except (OSError, ValueError, IndexError, struct.error):
            return r
        with ole:
            if not ole.exists(PROPS):
                return r
            streams = ole.listdir(streams=True, storages=False)
            msg = MapiObject(ole, streams, (), 32)
            names = read_nameid(ole)
            heads = msg.str(0x007D)
            hmsg = email.message_from_string(heads.replace("\r\n", "\n").strip() + "\n\n",
                                             policy=email.policy.default) if heads else None
            client = ""
            if hmsg is not None and hmsg.keys():
                client = mail._headers(r, hmsg)
                mail._route(r, hmsg)
            used = _message(r, msg, hmsg is not None and bool(hmsg.keys()))
            _recipients(r, ole, streams, (), msg.codec)
            used |= _named(r, msg, names)
            used |= _contact(r, msg)
            _integrity(r, msg, msg.raw_len, 32)
            _attachments(f, ctx, r, ole, streams, (), msg.codec, "MULTIPARTSIGNED" in msg.str(0x001A).upper())
            _rest(r, msg, names, used)
            if names:
                r.add(G_MORE, "Benannte Eigenschaften (Tabelle)", str(len(names)),
                      note="Outlook-eigene Zusatzfelder; die Tabelle stammt aus dem Postfach")
        if client:
            r.warnings.append(f"E-Mail verrät Absender, Empfänger und Mail-Programm ({client.split(' (')[0][:60]})")
        elif any(fld.risk == RISK_WARN for fs in r.groups.values() for fld in fs):
            r.warnings.append("Outlook-Nachricht verrät Absender, Empfänger, Zeiten und Postfach")
        elif not r.groups:
            r.add(G_MSG, "Hinweis", "keine Eigenschaften gefunden (leere oder beschädigte Nachricht)")
        if any("(Exchange-Adresse)" in fld.name for fs in r.groups.values() for fld in fs):
            r.warnings.append("Outlook-Nachricht enthält interne Exchange-Adressen (Organisation, Kürzel)")
        return r

