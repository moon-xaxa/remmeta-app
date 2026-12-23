"""E-Mails: `.eml` (RFC 5322/MIME) und Postfächer `.mbox` (nur Standardbibliothek `email`).

Eine E-Mail trägt viel mehr als Absender und Betreff: den **Weg über die Server** (Received-Kopfzeilen, oft mit der
IP-Adresse und dem Rechnernamen des Absenders), das **Mail-Programm** samt Version, die Zeitzone des Absenders,
Kennungen, die Nachrichten eines Verlaufs verbinden, Lesebestätigungs-Wünsche, Zählpixel und Anhänge (die rekursiv
weiter untersucht werden). Ein mbox-Postfach enthält viele solcher Nachrichten; Thunderbird lässt gelöschte
Nachrichten bis zum Komprimieren darin stehen.
"""

from __future__ import annotations

import base64
import datetime as dt
import email
import email.errors
import email.policy
import email.utils
import ipaddress
import re
from email.message import Message
from email.parser import BytesHeaderParser
from typing import Any

from .. import fmt
from ..base import Context, FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from ..sensitive import CAT_DEVICE_ID, CAT_LINK_ID, CAT_PERSON, CAT_SOFTWARE, CAT_TEXT, CAT_TIME
from .docutil import EMAIL_RE, add_child, add_path, signer_names, user_of_path

G_MAIL = "E-Mail"
G_ROUTE = "E-Mail: Serverweg"
G_PARTS = "E-Mail: Aufbau"
G_MORE = "E-Mail: weitere Kopfzeilen"
G_MBOX = "Mail-Postfach (mbox)"
G_MSGS = "Mail-Postfach: Nachrichten"
MAX_EML = 256 << 20
MAX_MBOX = 8 << 30
MAX_LIST = 300  # Zeilen in Listen (Teile, Nachrichten)

_PERSON_HDRS = [("From", "Von"), ("Sender", "Absender (Sender)"), ("Reply-To", "Antwort an"), ("To", "An"),
                ("Cc", "Kopie an (Cc)"), ("Bcc", "Blindkopie an (Bcc)"), ("Return-Path", "Rücksendeadresse"),
                ("Delivered-To", "Zugestellt an"), ("X-Original-To", "Ursprünglich an"),
                ("Envelope-To", "Umschlag-Empfänger"), ("Disposition-Notification-To", "Lesebestätigung an"),
                ("Return-Receipt-To", "Empfangsbestätigung an"), ("Organization", "Organisation"),
                ("X-Sender", "Absender (X-Sender)"), ("Resent-From", "Weitergeleitet von"),
                ("Resent-To", "Weitergeleitet an")]
_NOTES = {"Bcc": "Blindkopie steht nur in der Kopie des Absenders (z. B. „Gesendet“-Ordner)",
          "Disposition-Notification-To": "der Absender bittet um eine Lesebestätigung",
          "Delivered-To": "Postfach, in dem die Nachricht ankam",
          "Return-Path": "vom letzten Server eingetragen: wohin Fehlermeldungen gehen"}
_SOFTWARE_HDRS = [("User-Agent", "Mail-Programm (User-Agent)"), ("X-Mailer", "Mail-Programm (X-Mailer)"),
                  ("X-MimeOLE", "Erzeugt mit (X-MimeOLE)"), ("X-Newsreader", "Newsreader"),
                  ("X-MS-Exchange-Organization-AuthAs", "Exchange-Anmeldung")]
_LINK_HDRS = [("Message-ID", "Nachrichten-Kennung"), ("In-Reply-To", "Antwort auf"),
              ("X-GM-THRID", "Gmail-Verlauf"), ("Thread-Topic", "Verlaufsthema (Outlook)"),
              ("X-Universally-Unique-Identifier", "Apple-Mail-Kennung")]
_IP_HDRS = [("X-Originating-IP", "IP-Adresse des Absenders (X-Originating-IP)"),
            ("X-Forwarded-For", "Weitergeleitet für (X-Forwarded-For)"),
            ("X-Sender-IP", "IP-Adresse des Absenders (X-Sender-IP)"),
            ("X-Source-IP", "IP-Adresse der Quelle (X-Source-IP)")]
_SHOWN = {h.lower() for h, _ in _PERSON_HDRS + _SOFTWARE_HDRS + _LINK_HDRS + _IP_HDRS} | {
    "subject", "date", "received", "x-received", "references", "thread-index", "mime-version", "content-type",
    "content-transfer-encoding", "dkim-signature", "x-google-dkim-signature", "arc-seal", "arc-message-signature",
    "arc-authentication-results", "authentication-results", "received-spf", "list-id", "list-unsubscribe",
    "list-unsubscribe-post", "x-gmail-labels", "x-mozilla-status", "x-mozilla-status2", "x-mozilla-keys",
    "content-language", "accept-language", "autocrypt", "x-priority", "importance", "priority", "x-msmail-priority"}
_IP_RE = re.compile(r"\[?(?:IPv6:)?([0-9a-fA-F:]{3,39}:[0-9a-fA-F.]+|\d{1,3}(?:\.\d{1,3}){3})\]?")
# Heim-/Firmennetze und Provider-NAT; Dokumentations-Bereiche (TEST-NET) gelten hier als öffentlich
_LOCAL_NETS = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10",
                                                  "fc00::/7")]
_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,62}$")
_MOZ_FLAGS = {0x0001: "gelesen", 0x0002: "beantwortet", 0x0004: "markiert", 0x0008: "gelöscht",
              0x1000: "weitergeleitet"}
_TZ = {0: "UTC/GMT", 60: "MEZ", 120: "MESZ", -300: "US-Ostküste (EST)", -240: "US-Ostküste Sommer (EDT)",
       -480: "US-Westküste (PST)", -420: "US-Westküste Sommer (PDT)", 330: "Indien", 480: "China/Singapur",
       540: "Japan/Korea", 180: "Moskau/Türkei", 600: "Ostaustralien"}


# --- Hilfen ------------------------------------------------------------------------------------------------------

# Was ``email`` bei kaputten Kopfzeilen und Teilen wirft: Es prüft wenig und fällt je nach Schaden an vielen Stellen
_MAIL_ERRORS = (ValueError, LookupError, TypeError, AttributeError, AssertionError, RecursionError, NotImplementedError,
                email.errors.MessageError)


def _str(value: Any) -> str:
    """Kopfzeilenwert als Text; kaputte Kodierungen fallen auf den Rohtext zurück."""
    try:
        s = str(value)
    except _MAIL_ERRORS:  # defekte Kopfzeile
        s = getattr(value, "_raw", "") or repr(value)
    if any("\udc80" <= c <= "\udcff" for c in s):  # 8-Bit-Bytes ohne Kodierungsangabe (surrogateescape)
        b = s.encode("utf-8", "surrogateescape")
        try:
            s = b.decode("utf-8")
        except UnicodeDecodeError:
            s = b.decode("cp1252", "replace")
    return " ".join(s.split())


def _all(msg: Message, name: str) -> list[str]:
    raws = [v for k, v in msg.raw_items() if k.lower() == name.lower()]
    try:
        vals = msg.get_all(name) or []
    except _MAIL_ERRORS:  # nicht zu zerlegen: den Rohtext zeigen, statt die Zeile zu verschweigen
        vals = raws
    out = []
    for i, v in enumerate(vals):
        text = _str(v)
        if "\ufffd" in text and i < len(raws) and len(raws) == len(vals):
            raw = _str(raws[i])  # 8-Bit-Kopfzeile ohne Kodierungsangabe: selbst als UTF-8/cp1252 lesen
            if "=?" not in raw and "\ufffd" not in raw:
                text = raw
        out.append(text)
    return [v for v in out if v]


def _utc(d: dt.datetime | None) -> str:
    if d is None:
        return ""
    if d.tzinfo is None:
        return f"{d:%Y-%m-%d %H:%M:%S} (ohne Zeitzone)"
    return f"{d.astimezone(dt.UTC):%Y-%m-%d %H:%M:%S} UTC"


def _date(text: str) -> dt.datetime | None:
    try:
        return email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None


def _offset(d: dt.datetime) -> str:
    off = d.utcoffset()
    if off is None:
        return ""
    mins = int(off.total_seconds() // 60)
    sign = "+" if mins >= 0 else "-"
    text = f"UTC{sign}{abs(mins) // 60:02d}:{abs(mins) % 60:02d}"
    return text + (f" ({_TZ[mins]})" if mins in _TZ else "")


def _public_ips(text: str) -> tuple[list[str], list[str]]:
    """(öffentliche, private) IP-Adressen in einem Text."""
    pub, priv = [], []
    for m in _IP_RE.finditer(text):
        try:
            ip = ipaddress.ip_address(m.group(1))
        except ValueError:
            continue
        s = str(ip)
        if any(ip in n for n in _LOCAL_NETS if n.version == ip.version) or ip.is_loopback or ip.is_link_local or \
                ip.is_unspecified or ip.is_multicast:
            if s not in priv:
                priv.append(s)
        elif s not in pub:
            pub.append(s)
    return pub, priv


def _person(r: AnalyzerResult, group: str, label: str, value: str, note: str = "") -> None:
    r.add(group, label, value[:2000], risk=RISK_WARN, cat=CAT_PERSON, note=note)


# --- Serverweg ---------------------------------------------------------------------------------------------------

_RCV_FROM = re.compile(r"^\s*from\s+(\S+)(?:\s+\(([^()]*(?:\([^()]*\)[^()]*)*)\))?", re.I)
_RCV_BY = re.compile(r"\bby\s+(\S+)", re.I)
_RCV_WITH = re.compile(r"\bwith\s+([A-Za-z0-9/.-]+)", re.I)
_RCV_FOR = re.compile(r"\bfor\s+<?([^\s<>;]+@[^\s<>;]+)>?", re.I)


def parse_received(text: str) -> dict[str, Any]:
    head, _, when = text.rpartition(";")
    if not head:
        head, when = text, ""
    out: dict[str, Any] = {"raw": text, "time": _date(when.strip()) if when.strip() else None}
    if (m := _RCV_FROM.match(head)) is not None:
        out["helo"], out["from_info"] = m.group(1), m.group(2) or ""
    if (m := _RCV_BY.search(head)) is not None:
        out["by"] = m.group(1).rstrip(";")
    if (m := _RCV_WITH.search(head)) is not None:
        out["with"] = m.group(1)
    if (m := _RCV_FOR.search(head)) is not None:
        out["for"] = m.group(1)
    return out


def _submission(hop: dict[str, Any]) -> bool:
    """Einlieferung durch ein Mail-Programm (Anmeldung beim Server bzw. Webmail)."""
    w = str(hop.get("with", "")).upper()
    raw = hop["raw"].lower()
    return w.endswith(("SA", "A")) and w not in ("SMTP", "ESMTP") or w.startswith("HTTP") or \
        "authenticated sender" in raw or "(authenticated" in raw or "via submission" in raw


def _route(r: AnalyzerResult, msg: Message) -> None:
    hops = [parse_received(t) for t in reversed(_all(msg, "Received"))]
    if not hops:
        return
    r.add(G_ROUTE, "Stationen", str(len(hops)),
          note="jede Station (Server) trägt sich oben ein; hier von der ersten zur letzten")
    prev: dt.datetime | None = None
    sender_ip = False
    for i, hop in enumerate(hops, 1):
        frm = hop.get("helo", "")
        info = hop.get("from_info", "")
        pub, priv = _public_ips(f"{frm} {info}")
        parts = []
        if frm:
            parts.append(frm + (f" ({info})" if info else ""))
        parts.append("→ " + hop.get("by", "?"))
        if hop.get("with"):
            parts.append(f"[{hop['with']}]")
        t = hop.get("time")
        if t:
            delay = ""
            if prev is not None and t.tzinfo and prev.tzinfo:
                secs = int((t - prev).total_seconds())
                delay = f", {'+' if secs >= 0 else ''}{fmt.duration(secs) if abs(secs) >= 60 else f'{secs} s'}"
            parts.append(f"– {_utc(t)}{delay}")
            prev = t
        value = " ".join(parts)
        sub = _submission(hop)
        if sub and pub and not sender_ip:
            sender_ip = True
            r.add(G_ROUTE, f"Station {i}", value, risk=RISK_WARN,
                  note="Einlieferung durch das Mail-Programm: die IP-Adresse ist sehr wahrscheinlich die des "
                       "Absender-Anschlusses (verrät Anbieter und ungefähren Ort)")
            r.add(G_ROUTE, "IP-Adresse des Absenders", ", ".join(pub), risk=RISK_WARN, cat=CAT_DEVICE_ID)
            helo = frm
            if (m := re.search(r"\bhelo=([^\s)\]]+)", info, re.I)) is not None:
                helo = m.group(1)  # Exim: „from [IP] (helo=NAME)“
            if helo and _HOST_RE.match(helo.strip("[]")) and not _IP_RE.fullmatch(helo.strip("[]")) and \
                    ":" not in helo:
                r.add(G_ROUTE, "Rechnername des Absenders", helo, risk=RISK_WARN, cat=CAT_DEVICE_ID,
                      note="so meldete sich der Rechner beim Server (HELO); oft der Windows-Gerätename")
        elif i == 1 and (pub or priv):
            r.add(G_ROUTE, f"Station {i}", value, risk=RISK_INFO,
                  note="erste Station: Absender-Rechner oder Mailserver des Absenders")
        else:
            r.add(G_ROUTE, f"Station {i}", value)
        if i == 1 and priv:
            r.add(G_ROUTE, "Lokale Netzwerkadresse", ", ".join(priv), risk=RISK_INFO, cat=CAT_DEVICE_ID,
                  note="Adresse im Heim- oder Firmennetz des Absenders")
        if hop.get("for"):
            _person(r, G_ROUTE, f"Station {i}: für", hop["for"], "Empfängeradresse, die der Server eingetragen hat")
    for raw in _all(msg, "X-Received"):
        r.add(G_ROUTE, "Interne Station (X-Received)", raw[:500])
    for raw in _all(msg, "Authentication-Results")[:3]:
        res = ", ".join(f"{k.upper()} {v}" for k, v in re.findall(r"\b(spf|dkim|dmarc|arc)=(\w+)", raw, re.I))
        r.add(G_ROUTE, "Prüfung beim Empfang", res or raw[:300], note=raw.split(";")[0][:100])
    for raw in _all(msg, "DKIM-Signature")[:4]:
        d = re.search(r"\bd=([^;\s]+)", raw)
        s = re.search(r"\bs=([^;\s]+)", raw)
        t = re.search(r"\bt=(\d+)", raw)
        val = (d.group(1) if d else "?") + (f" (Schlüssel {s.group(1)})" if s else "")
        if t:
            val += f", signiert {_utc(dt.datetime.fromtimestamp(int(t.group(1)), dt.UTC))}"
        r.add(G_ROUTE, "DKIM-Signatur", val, note="Domain, die die Nachricht signiert hat")


# --- Mail-Programm -----------------------------------------------------------------------------------------------

def guess_client(msg: Message) -> str:
    """Vermutung aus Message-ID und MIME-Grenzen, wenn kein User-Agent/X-Mailer da ist."""
    mid = " ".join(_all(msg, "Message-ID"))
    bounds = []
    for part in msg.walk():
        try:
            b = part.get_boundary()
        except _MAIL_ERRORS:  # nur für die Vermutung des Programms
            b = None
        if b:
            bounds.append(b)
    bnd = " ".join(bounds)
    if "@mail.gmail.com" in mid or re.search(r"\b0{6,}[0-9a-f]{20,}\b", bnd):
        return "Gmail"
    if re.search(r"\.(?:prod|eurprd\d*)\.outlook\.com", mid, re.I) or ".outlook.com" in bnd:
        return "Outlook / Microsoft 365"
    if "Apple-Mail" in bnd:
        return "Apple Mail"
    if re.search(r"^-{12}[0-9A-Za-z]{20,}$", bnd.split(" ")[0] if bnd else ""):
        return "Thunderbird"
    if "_NextPart_" in bnd:
        return "Outlook (klassisch) bzw. Windows Mail"
    if "=_Part_" in bnd:
        return "JavaMail (Webmail oder Server-Anwendung)"
    if bnd.startswith("b1_") or "b1=_" in bnd:
        return "PHPMailer (Website/Formular)"
    if "@yahoo.com" in mid or "@mail.yahoo.com" in mid:
        return "Yahoo Mail"
    if "@mx.google.com" in mid:
        return "Google (automatisch erzeugt)"
    return ""


def thread_index_time(value: str) -> dt.datetime | None:
    """Outlook-„Thread-Index“: die ersten 6 Bytes sind der obere Teil einer FILETIME (Beginn des Verlaufs)."""
    try:
        raw = base64.b64decode(value.strip() + "==", validate=False)
    except (ValueError, TypeError):
        return None
    return thread_index_raw(raw)


def thread_index_raw(raw: bytes) -> dt.datetime | None:
    """Wie ``thread_index_time``, aber aus den Bytes (Outlook-MSG: Konversationsindex)."""
    if len(raw) < 22:
        return None
    ft = int.from_bytes(raw[:6], "big") << 16
    try:
        return dt.datetime(1601, 1, 1, tzinfo=dt.UTC) + dt.timedelta(microseconds=ft // 10)
    except OverflowError:
        return None


def _headers(r: AnalyzerResult, msg: Message) -> str:
    """Kopfzeilen deuten. Gibt das Mail-Programm (oder die Vermutung) zurück."""
    raws = [str(v) for k, v in msg.raw_items() if k.lower() == "subject"]
    for i, subj in enumerate(_all(msg, "Subject")[:3]):
        raw = _str(raws[i]) if i < len(raws) else ""
        r.add(G_MAIL, "Betreff" if i == 0 else f"Betreff ({i + 1}. Kopfzeile)", subj[:1000], risk=RISK_WARN,
              cat=CAT_TEXT, note=f"Kodierung fehlerhaft, Rohtext: {raw[:200]}" if "\ufffd" in subj and raw else "")
    for name, label in _PERSON_HDRS:
        for v in _all(msg, name):
            _person(r, G_MAIL, label, v, _NOTES.get(name, ""))
    for raw in _all(msg, "Date")[:1]:
        d = _date(raw)
        if d is None:
            r.add(G_MAIL, "Datum", raw, risk=RISK_INFO, cat=CAT_TIME, note="nicht lesbar")
            continue
        r.add(G_MAIL, "Gesendet", _utc(d), risk=RISK_INFO, cat=CAT_TIME, note=f"laut Absender-Programm: {raw}")
        if (z := _offset(d)) and d.utcoffset() is not None:
            r.add(G_MAIL, "Zeitzone des Absenders", z, risk=RISK_INFO, cat=CAT_TIME,
                  note="Uhr des sendenden Geräts bzw. Servers")
    client = ""
    for name, label in _SOFTWARE_HDRS:
        for v in _all(msg, name):
            r.add(G_MAIL, label, v[:500], risk=RISK_INFO, cat=CAT_SOFTWARE,
                  note="Build-Nummer verrät die genaue iOS/macOS-Version" if re.search(r"(iPhone|iPad|Apple) Mail \(", v)
                  else "")
            client = client or v
    if not client and (guess := guess_client(msg)):
        r.add(G_MAIL, "Mail-Programm (Vermutung)", guess, risk=RISK_INFO, cat=CAT_SOFTWARE,
              note="erkannt an Nachrichten-Kennung und MIME-Grenzen")
        client = guess
    for name, label in _LINK_HDRS:
        for v in _all(msg, name)[:1]:
            note = ""
            if name == "Message-ID" and "@" in v:
                note = f"vom Programm bzw. Server des Absenders vergeben (Teil nach @: {v.split('@')[-1].strip('<> ')})"
            r.add(G_MAIL, label, v[:500], risk=RISK_INFO, cat=CAT_LINK_ID if name != "Thread-Topic" else CAT_TEXT,
                  note=note)
    refs = " ".join(_all(msg, "References")).split()
    if refs:
        r.add(G_MAIL, "Verweise auf frühere Nachrichten", str(len(refs)), risk=RISK_INFO, cat=CAT_LINK_ID,
              note="Kennungen der Nachrichten dieses Verlaufs (References)")
    for v in _all(msg, "Thread-Index")[:1]:
        t = thread_index_time(v)
        r.add(G_MAIL, "Verlauf begonnen (Thread-Index)", _utc(t) if t else v, risk=RISK_INFO,
              cat=CAT_TIME if t else CAT_LINK_ID, note="aus Outlooks Thread-Index: Zeitpunkt der ersten Nachricht")
    for name, label in _IP_HDRS:
        for v in _all(msg, name):
            r.add(G_MAIL, label, v, risk=RISK_WARN, cat=CAT_DEVICE_ID, note="verrät Anschluss und ungefähren Ort")
    for name in ("Content-Language", "Accept-Language"):
        for v in _all(msg, name)[:1]:
            r.add(G_MAIL, "Sprache" if name == "Content-Language" else "Sprachen des Absenders", v, risk=RISK_INFO)
    for name in ("X-Priority", "Importance", "Priority", "X-MSMail-Priority"):
        for v in _all(msg, name)[:1]:
            r.add(G_MAIL, f"Wichtigkeit ({name})", v)
    for v in _all(msg, "List-Id")[:1]:
        r.add(G_MAIL, "Verteiler (List-Id)", v, risk=RISK_INFO, cat=CAT_TEXT)
    for v in _all(msg, "List-Unsubscribe")[:1]:
        r.add(G_MAIL, "Abmelde-Link", v[:500], risk=RISK_INFO, cat=CAT_LINK_ID,
              note="enthält oft eine Kennung des Empfängers")
    for v in _all(msg, "X-Gmail-Labels")[:1]:
        r.add(G_MAIL, "Gmail-Labels", v, risk=RISK_WARN, cat=CAT_TEXT, note="Ordner/Labels im Postfach des Besitzers")
    for v in _all(msg, "Autocrypt")[:1]:
        addr = re.search(r"addr=([^;\s]+)", v)
        key = re.search(r"keydata=(.*)", v)
        _person(r, G_MAIL, "Autocrypt (öffentlicher Schlüssel)",
                (addr.group(1) if addr else "?") + (f", Schlüssel {fmt.size(len(key.group(1)) * 3 // 4)}" if key else ""),
                "verschlüsselungsfähiges Programm (z. B. Thunderbird, Delta Chat)")
    _moz(r, G_MAIL, msg)
    shown_more = 0
    seen: set[str] = set()
    for k in msg.keys():
        kl = k.lower()
        if kl in _SHOWN or kl in seen:
            continue
        seen.add(kl)
        for v in _all(msg, k):
            if shown_more >= 150:
                break
            shown_more += 1
            if EMAIL_RE.search(v):
                _person(r, G_MORE, k, v[:1000])
            else:
                r.add(G_MORE, k, v[:1000], risk=RISK_INFO if kl.startswith("x-") else "")
    return client


def _moz(r: AnalyzerResult, group: str, msg: Message) -> bool:
    """Thunderbird-Statuskopfzeile deuten. True, wenn die Nachricht als gelöscht markiert ist."""
    for v in _all(msg, "X-Mozilla-Status")[:1]:
        try:
            flags = int(v, 16)
        except ValueError:
            continue
        names = [n for bit, n in _MOZ_FLAGS.items() if flags & bit]
        r.add(group, "Thunderbird-Status", ", ".join(names) or "ungelesen",
              risk=RISK_WARN if flags & 0x0008 else "",
              note="als gelöscht markiert, steht aber noch in der Datei" if flags & 0x0008 else "")
        return bool(flags & 0x0008)
    return False


# --- MIME-Aufbau und Anhänge -------------------------------------------------------------------------------------

_REMOTE_IMG = re.compile(rb"<img\b[^>]*\bsrc\s*=\s*[\"']?(https?://[^\"'\s>]+)", re.I)
_PIXEL = re.compile(rb"<img\b(?=[^>]*\b(?:width\s*=\s*[\"']?[01](?:px)?\b|width\s*:\s*[01]px))"
                    rb"(?=[^>]*\b(?:height\s*=\s*[\"']?[01](?:px)?\b|height\s*:\s*[01]px))[^>]*>", re.I)


_RAW_FILENAME = re.compile(r'\b(?:file)?name\*?\d*\*?\s*=\s*("[^"]*"|[^;\s]+)', re.I)
_RAW_NAME = re.compile(r'\b(?:file)?name\s*=\s*"([^"]*\\[^"]*)"', re.I)


def _part_name(part: Message) -> str:
    try:
        name = _str(part.get_filename() or "")
    except _MAIL_ERRORS:  # Angabe nicht zu zerlegen: Namen aus dem Rohtext nehmen
        found = [m.group(1).strip('"') for key, raw in part.raw_items()
                 if key.lower() in ("content-disposition", "content-type") and (m := _RAW_FILENAME.search(str(raw)))]
        name = found[0] if found else ""
    if name and "\\" not in name:
        # Alte Programme schicken „C:\Pfad\Datei“ ungeschützt; der Parser entfernt dann die Backslashes
        for key, raw in part.raw_items():
            if key.lower() in ("content-disposition", "content-type") and \
                    (m := _RAW_NAME.search(str(raw))) is not None and m.group(1).replace("\\", "") == name:
                return m.group(1)
    return name


def _payload(part: Message) -> bytes | None:
    """Inhalt eines Teils; None, wenn er sich nicht dekodieren lässt."""
    try:
        if part.get_content_type() == "message/rfc822":
            sub = part.get_payload()
            if isinstance(sub, list) and sub:
                return sub[0].as_bytes()
        data = part.get_payload(decode=True)
    except _MAIL_ERRORS:
        return None
    return data if isinstance(data, bytes) else b""


def _walk(part: Message):
    """Wie ``Message.walk``, steigt aber nicht in weitergeleitete Nachrichten (die werden eigene Kind-Dateien)."""
    yield part
    if part.get_content_type() == "message/rfc822":
        return
    if part.is_multipart():
        for sub in part.get_payload():
            if isinstance(sub, Message):
                yield from _walk(sub)


def _parts(f: FileInput, ctx: Context, r: AnalyzerResult, msg: Message) -> None:
    rows = 0
    remote: list[str] = []
    pixels = 0
    names: dict[str, int] = {}
    broken: list[str] = []
    for part in _walk(msg):
        ctype = part.get_content_type()
        if rows >= MAX_LIST:
            break
        if part.is_multipart() and ctype != "message/rfc822":
            rows += 1
            r.add(G_PARTS, f"Teil {rows}", ctype)
            if ctype == "multipart/encrypted":
                r.warnings.append("E-Mail ist verschlüsselt: nur die Kopfzeilen sind lesbar")
            continue
        data = _payload(part)
        if data is None:
            broken.append(f"Teil {rows + 1}")
            data = b""
        name = _part_name(part)
        disp = part.get_content_disposition() or ""
        cte = _str(part.get("Content-Transfer-Encoding", "")).lower()
        charset = part.get_content_charset() or ""
        bits = [ctype, fmt.size(len(data))]
        if charset:
            bits.append(charset)
        if cte:
            bits.append(cte)
        if disp:
            bits.append({"attachment": "Anhang", "inline": "eingebettet"}.get(disp, disp))
        if part.get("Content-ID"):
            bits.append("Content-ID")
        rows += 1
        r.add(G_PARTS, f"Teil {rows}" + (f": {name}" if name else ""), ", ".join(bits))
        if name and (user_of_path(name) or re.match(r"(?:[A-Za-z]:\\|/Users/|/home/)", name)):
            add_path(r, G_PARTS, "Anhangname mit Pfad", name, "das Mail-Programm hat den ganzen Pfad mitgeschickt")
        for p in ("creation-date", "modification-date", "read-date"):
            if (v := part.get_param(p, header="content-disposition")):
                d = _date(_str(v))
                r.add(G_PARTS, f"{name or 'Teil'}: " + {"creation-date": "erstellt", "modification-date": "geändert",
                                                         "read-date": "gelesen"}[p],
                      _utc(d) if d else _str(v), risk=RISK_INFO, cat=CAT_TIME,
                      note="Dateizeit des Anhangs auf dem Rechner des Absenders")
        if ctype in ("application/pkcs7-mime", "application/x-pkcs7-mime") and \
                (part.get_param("smime-type") or "").lower() not in ("signed-data", "certs-only"):
            r.add(G_PARTS, "Verschlüsselt (S/MIME)", fmt.size(len(data)), risk=RISK_INFO,
                  note="Inhalt und Anhänge sind nur mit dem Schlüssel des Empfängers lesbar")
            r.warnings.append("E-Mail ist verschlüsselt: nur die Kopfzeilen sind lesbar")
        if ctype in ("application/pkcs7-signature", "application/x-pkcs7-signature"):
            for n in signer_names(data):
                _person(r, G_PARTS, "S/MIME-Signatur von", n, "aus dem Zertifikat des Absenders")
        elif ctype == "application/pgp-signature":
            r.add(G_PARTS, "PGP-Signatur", fmt.size(len(data)), risk=RISK_INFO, cat=CAT_LINK_ID,
                  note="enthält die Schlüssel-ID des Absenders")
        elif ctype in ("application/ms-tnef", "application/vnd.ms-tnef"):
            r.add(G_PARTS, "Outlook-Daten (winmail.dat)", fmt.size(len(data)), risk=RISK_INFO,
                  note="Outlook-eigenes Format mit Formatierung und oft weiteren Anhängen")
        if ctype == "text/html" and not name:
            for m in _REMOTE_IMG.finditer(data):
                u = m.group(1).decode("ascii", "replace")
                if u not in remote:
                    remote.append(u)
            pixels += len(_PIXEL.findall(data))
        if not data or (ctype.startswith("text/") and ctype not in _TEXT_CHILDREN and not name
                        and disp != "attachment"):
            continue
        child = name or f"teil{rows}{_ext(ctype)}"
        if ctype == "message/rfc822":
            child = name or "weitergeleitet.eml"
        names[child] = names.get(child, 0) + 1
        if names[child] > 1:
            stem, dot, ext = child.rpartition(".")
            child = f"{stem} ({names[child]}).{ext}" if dot else f"{child} ({names[child]})"
        add_child(f, ctx, r.children, child, data, "E-Mail-Anhang" if disp != "inline" else "E-Mail (eingebettet)")
    r.unread(G_PARTS, broken)
    if remote:
        r.add(G_PARTS, "Bilder aus dem Netz", f"{len(remote)} (z. B. {remote[0][:200]})", risk=RISK_INFO,
              cat=CAT_LINK_ID, note="beim Öffnen lädt das Mail-Programm sie nach; der Absender erfährt so, wann "
                                    "und von wo geöffnet wurde")
    if pixels:
        r.add(G_PARTS, "Zählpixel", str(pixels), risk=RISK_WARN, cat=CAT_LINK_ID,
              note="1×1-Bild zum Nachverfolgen, ob und wann die Nachricht geöffnet wurde")
        r.warnings.append("E-Mail enthält Zählpixel (Lesebestätigung ohne Nachfrage)")


_TEXT_CHILDREN = ("text/calendar", "text/vcard", "text/x-vcard")  # Einladung/Kontakt: Organisator, Ort, Teilnehmer


def _ext(ctype: str) -> str:
    return {"text/plain": ".txt", "text/html": ".html", "text/calendar": ".ics", "text/vcard": ".vcf", "text/x-vcard": ".vcf", "message/rfc822": ".eml",
            "image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif", "application/pdf": ".pdf",
            "application/ms-tnef": ".dat", "application/pgp-signature": ".asc",
            "application/pkcs7-signature": ".p7s"}.get(ctype, ".bin")


class EmailDetails:
    name = "E-Mail (EML)"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "email" and 0 < f.size <= MAX_EML

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        msg = email.message_from_bytes(bytes(f.data), policy=email.policy.default)
        client = _headers(r, msg)
        _route(r, msg)
        _parts(f, ctx, r, msg)
        if msg.defects:
            r.add(G_PARTS, "Formfehler", ", ".join(sorted({type(d).__name__ for d in msg.defects}))[:500],
                  note="vom Python-Mailparser bemerkt; oft harmlos")
        if not r.groups:
            r.add(G_MAIL, "Hinweis", "keine Kopfzeilen gefunden")
        if client:
            r.warnings.append(f"E-Mail verrät Absender, Empfänger und Mail-Programm ({client.split(' (')[0][:60]})")
        return r


# --- mbox --------------------------------------------------------------------------------------------------------

_FROM_LINE = re.compile(rb"^From (\S*) +([A-Z][a-z]{2} [A-Z][a-z]{2} [ \d]?\d \d\d:\d\d(?::\d\d)?[^\r\n]*)\r?$", re.M)


def split_mbox(data: Any) -> list[tuple[int, int, bytes, bytes]]:
    """(Anfang, Ende, Umschlag-Absender, Umschlag-Datum) je Nachricht; Anfang zeigt hinter die From_-Zeile."""
    starts = [(m.start(), m.end(), m.group(1), m.group(2)) for m in _FROM_LINE.finditer(data)]
    out = []
    for i, (s, e, who, when) in enumerate(starts):
        end = starts[i + 1][0] if i + 1 < len(starts) else len(data)
        out.append((e + (2 if data[e:e + 2] == b"\r\n" else 1 if data[e:e + 1] == b"\n" else 0), end, who, when))
    return out


class MboxDetails:
    name = "Mail-Postfach (mbox)"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "mbox" and 0 < f.size <= MAX_MBOX

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        data = f.data
        msgs = split_mbox(data)
        r.add(G_MBOX, "Nachrichten", str(len(msgs)))
        if not msgs:
            r.add(G_MBOX, "Hinweis", "keine Nachrichten erkannt: Trennzeilen („From …“ mit Datum) fehlen oder sind "
                                     "ungewöhnlich aufgebaut (beschädigt?)")
            return r
        parser = BytesHeaderParser(policy=email.policy.default)
        senders: dict[str, int] = {}
        dates: list[dt.datetime] = []
        deleted = 0
        programs: dict[str, int] = {}
        labels: dict[str, int] = {}
        broken: list[str] = []
        marks = {"X-Mozilla-Status": "Thunderbird", "X-GM-THRID": "Gmail (Google Takeout)",
                 "X-Gmail-Labels": "Gmail (Google Takeout)", "X-Apple-Mail-Remote-Attachments": "Apple Mail",
                 "X-Evolution-Source": "Evolution", "Status": "mutt/Unix-Mailprogramm"}
        for i, (s, e, who, when) in enumerate(msgs, 1):
            head = bytes(data[s:min(e, s + 256 * 1024)])
            try:
                h = parser.parsebytes(head)
            except _MAIL_ERRORS:
                h = Message()
                broken.append(f"Nachricht {i}")
            for k, prog in marks.items():
                if h.get(k) is not None:
                    programs[prog] = programs.get(prog, 0) + 1
                    break
            for lab in (_all(h, "X-Gmail-Labels") or [""])[0].split(","):
                if lab.strip():
                    labels[lab.strip()] = labels.get(lab.strip(), 0) + 1
            frm = (_all(h, "From") or [who.decode("latin-1")])[0]
            senders[frm] = senders.get(frm, 0) + 1
            subj = (_all(h, "Subject") or [""])[0]
            d = _date((_all(h, "Date") or [""])[0])
            if d and d.tzinfo:
                dates.append(d)
            is_del = _moz(AnalyzerResult(), "", h)
            deleted += is_del
            if i <= MAX_LIST:
                r.add(G_MSGS, f"Nachricht {i}", f"{_utc(d) if d else '?'} – {frm[:120]} – {subj[:200]}"
                      + (" (gelöscht)" if is_del else ""), risk=RISK_WARN, cat=CAT_PERSON,
                      note=f"{fmt.size(e - s)}")
            name = re.sub(r"[^\w .-]+", "_", subj)[:40].strip() or "nachricht"
            add_child(f, ctx, r.children, f"{i:04d} {name}.eml", bytes(data[s:e]), "mbox-Nachricht",
                      note="gelöscht (Thunderbird)" if is_del else "")
        if len(msgs) > MAX_LIST:
            r.add(G_MSGS, "Weitere Nachrichten", f"{len(msgs) - MAX_LIST} (nicht einzeln aufgeführt)")
        r.unread(G_MBOX, broken)
        if dates:
            r.add(G_MBOX, "Zeitraum", f"{_utc(min(dates))} bis {_utc(max(dates))}", risk=RISK_INFO, cat=CAT_TIME)
        top = sorted(senders.items(), key=lambda kv: -kv[1])[:10]
        r.add(G_MBOX, "Häufigste Absender", "; ".join(f"{k[:100]} ({n})" for k, n in top), risk=RISK_WARN,
              cat=CAT_PERSON)
        if programs:
            r.add(G_MBOX, "Erzeugt von (Vermutung)", ", ".join(sorted(programs, key=lambda k: -programs[k])),
                  risk=RISK_INFO, cat=CAT_SOFTWARE, note="erkannt an programmeigenen Kopfzeilen")
        if labels:
            top = sorted(labels.items(), key=lambda kv: -kv[1])[:15]
            r.add(G_MBOX, "Gmail-Labels", "; ".join(f"{k[:60]} ({n})" for k, n in top), risk=RISK_WARN, cat=CAT_TEXT,
                  note="Ordner/Labels im Postfach des Besitzers (Google Takeout)")
        envelope = {w.decode("latin-1") for _, _, w, _ in msgs}
        if envelope == {"-"}:
            r.add(G_MBOX, "Umschlag-Absender", "„-“ (typisch für Thunderbird)")
        if deleted:
            r.add(G_MBOX, "Gelöschte Nachrichten", str(deleted), risk=RISK_WARN, cat=CAT_TEXT,
                  note="in Thunderbird gelöscht, aber noch nicht komprimiert: Inhalt steht noch in der Datei")
            r.warnings.append(f"Postfach enthält {deleted} gelöschte, aber noch vollständige Nachricht(en)")
        skipped = len(msgs) - len(r.children)
        if skipped > 0:
            r.add(G_MBOX, "Nicht einzeln untersucht", f"{skipped} Nachrichten (Grenze für eingebettete Dateien)")
        return r
