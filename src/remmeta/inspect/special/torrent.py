"""Torrent-Dateien (BitTorrent v1, v2 und hybrid): Ersteller-Programm, Erstellzeit, Tracker, Dateiliste.

Eine `.torrent` enthält keine Inhalte, aber oft Persönliches: den **Passkey** im Tracker-Link (bei privaten
Trackern eindeutig für ein Benutzerkonto), DHT-Knoten mit der **IP-Adresse** des Erstellers, Kommentare und die
Namen aller Dateien (mit Spuren wie `Thumbs.db` oder `.DS_Store`, die das Betriebssystem verraten).
Eigener bencode-Leser (gut 40 Zeilen): Die verbreiteten Pakete stehen unter GPL oder der BitTorrent-Lizenz.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import ipaddress
import re
from collections import Counter

from .. import fmt
from ..base import Context, FileInput
from ..model import RISK_INFO, RISK_WARN, AnalyzerResult
from ..sensitive import CAT_LINK_ID, CAT_PERSON, CAT_SECRET, CAT_SOFTWARE, CAT_TEXT, CAT_TIME
from .docutil import EMAIL_RE, user_of_path

G = "Torrent"
G_FILES = "Torrent: Dateien"
G_MORE = "Torrent: weitere Angaben"
MAX_TORRENT = 64 << 20
MAX_FILES = 60
MAX_DEPTH = 64


class BencodeError(ValueError):
    pass


def _decode(b: bytes, i: int, depth: int):
    if depth > MAX_DEPTH:
        raise BencodeError("zu tief verschachtelt")
    if i >= len(b):
        raise BencodeError("vorzeitiges Ende")
    c = b[i:i + 1]
    if c == b"i":
        end = b.index(b"e", i)
        return int(b[i + 1:end]), end + 1
    if c == b"l":
        out, i = [], i + 1
        while b[i:i + 1] != b"e":
            v, i = _decode(b, i, depth + 1)
            out.append(v)
        return out, i + 1
    if c == b"d":
        d, i = {}, i + 1
        while b[i:i + 1] != b"e":
            k, i = _decode(b, i, depth + 1)
            if not isinstance(k, bytes):
                raise BencodeError("Schlüssel ist kein Text")
            v, i = _decode(b, i, depth + 1)
            d[k.decode("utf-8", "replace")] = v
        return d, i + 1
    if c.isdigit():
        colon = b.index(b":", i)
        n = int(b[i:colon])
        if n < 0 or colon + 1 + n > len(b):
            raise BencodeError("Text länger als die Datei")
        return b[colon + 1:colon + 1 + n], colon + 1 + n
    raise BencodeError(f"unerwartetes Zeichen an Stelle {i}")


def parse_torrent(b: bytes) -> tuple[dict, tuple[int, int] | None, int]:
    """Oberstes Wörterbuch, Lage des info-Wörterbuchs (für den Info-Hash) und Ende der bencode-Daten."""
    if b[:1] != b"d":
        raise BencodeError("beginnt nicht mit einem Wörterbuch")
    top: dict = {}
    span = None
    i = 1
    while b[i:i + 1] != b"e":
        k, i = _decode(b, i, 1)
        if not isinstance(k, bytes):
            raise BencodeError("Schlüssel ist kein Text")
        start = i
        v, i = _decode(b, i, 1)
        key = k.decode("utf-8", "replace")
        top[key] = v
        if key == "info":
            span = (start, i)
    return top, span, i + 1


def _s(v, enc: str = "utf-8") -> str:
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.decode(enc if enc.lower() not in ("utf-8", "utf8") else "cp1252", "replace")
    return str(v)


def _pref(d: dict, key: str, enc: str):
    """„name.utf-8“ u. Ä. (von älteren Programmen zusätzlich geschrieben) hat Vorrang."""
    v = d.get(key + ".utf-8")
    return v if v is not None else d.get(key)


_PASSKEY = re.compile(r"(?:passkey|authkey|torrent_pass|pid|key|uid|token|apikey|api_key|secure)=([A-Za-z0-9_-]{6,})",
                      re.I)
_PATH_KEY = re.compile(r"/([A-Fa-f0-9]{16,64}|[A-Za-z0-9]{24,64})(?=/announce)")
_PATH_KEY2 = re.compile(r"/announce(?:\.php)?/([A-Fa-f0-9]{16,64}|[A-Za-z0-9]{24,64})(?![\w])")  # …/announce/<Passkey>
_BOOTSTRAP = ("router.bittorrent.com", "router.utorrent.com", "dht.transmissionbt.com", "router.bitcomet.com",
              "dht.libtorrent.org", "dht.aelitis.com")
_OS_TRACES = {"thumbs.db": "Windows", "desktop.ini": "Windows", ".ds_store": "macOS", "__macosx": "macOS",
              ".localized": "macOS", ".directory": "Linux (KDE)"}


def _mask(secret: str) -> str:
    return secret[:4] + "…" + f" ({len(secret)} Zeichen)"


def _tracker(r: AnalyzerResult, label: str, url: str) -> bool:
    """Tracker-Adresse melden, einen Passkey darin maskiert. True, wenn ein Passkey gefunden wurde."""
    m = _PASSKEY.search(url) or _PATH_KEY.search(url) or _PATH_KEY2.search(url)
    if not m:
        r.add(G, label, url[:500], risk=RISK_INFO)
        return False
    masked = url[:m.start(1)] + _mask(m.group(1)) + url[m.end(1):]
    r.add(G, label, masked[:500], risk=RISK_WARN, cat=CAT_SECRET,
          note="persönlicher Schlüssel (Passkey) des Benutzerkontos beim Tracker; verrät, wer die Datei geladen hat")
    return True


def _time(v) -> str:
    if not isinstance(v, int) or v <= 0:
        return str(v)
    try:
        return f"{dt.datetime.fromtimestamp(v, dt.UTC):%Y-%m-%d %H:%M:%S} UTC"
    except (OverflowError, OSError, ValueError):
        return str(v)


def _files_v1(info: dict, enc: str) -> list[tuple[str, int, dict]]:
    name = _s(_pref(info, "name", enc), enc)
    if isinstance(info.get("files"), list):
        out = []
        for fe in info["files"]:
            if not isinstance(fe, dict):
                continue
            parts = _pref(fe, "path", enc) or []
            path = "/".join(_s(p, enc) for p in parts) if isinstance(parts, list) else _s(parts, enc)
            out.append((f"{name}/{path}", fe.get("length") if isinstance(fe.get("length"), int) else 0, fe))
        return out
    return [(name, info.get("length") if isinstance(info.get("length"), int) else 0, info)]


def _files_v2(tree: dict, prefix: str, out: list, depth: int = 0) -> None:
    if depth > MAX_DEPTH or len(out) > 100_000:
        return
    for k, v in tree.items():
        if not isinstance(v, dict):
            continue
        if k == "" and isinstance(v, dict):
            out.append((prefix, v.get("length") if isinstance(v.get("length"), int) else 0, v))
        else:
            _files_v2(v, f"{prefix}/{k}" if prefix else k, out, depth + 1)


class TorrentDetails:
    name = "Torrent"

    def can_analyze(self, f: FileInput, ctx: Context) -> bool:
        return f.kind.kind == "torrent" and 0 < f.size <= MAX_TORRENT

    def analyze(self, f: FileInput, ctx: Context) -> AnalyzerResult:
        r = AnalyzerResult()
        b = bytes(f.data)
        try:
            top, span, end = parse_torrent(b)
        except (BencodeError, ValueError, IndexError) as e:
            r.add(G, "Fehler", f"kein gültiges bencode – beschädigt oder abgeschnitten? ({str(e)[:120]})")
            return r
        enc = _s(top.get("encoding", b"utf-8"))
        info = top.get("info") if isinstance(top.get("info"), dict) else {}
        version = info.get("meta version")
        has_v1 = "pieces" in info
        kind = "v2" if version == 2 and not has_v1 else "hybrid (v1 + v2)" if version == 2 else "v1"
        r.add(G, "Format", f"BitTorrent {kind}")
        if "name" in info:
            r.add(G, "Name", _s(_pref(info, "name", enc), enc), risk=RISK_INFO, cat=CAT_TEXT)
        created = _pref(top, "created by", enc)
        if created:
            r.add(G, "Erstellt mit", _s(created, enc), risk=RISK_INFO, cat=CAT_SOFTWARE,
                  note="Torrent-Programm und Version")
        if "creation date" in top:
            r.add(G, "Erstellt am", _time(top["creation date"]), risk=RISK_INFO, cat=CAT_TIME)
        comment = _pref(top, "comment", enc)
        if comment:
            text = _s(comment, enc)
            r.add(G, "Kommentar", text[:2000], risk=RISK_WARN, cat=CAT_TEXT)
            for m in dict.fromkeys(EMAIL_RE.findall(text)):
                r.add(G, "E-Mail-Adresse (Kommentar)", m, risk=RISK_WARN, cat=CAT_PERSON)
        passkeys = 0
        trackers: list[str] = []
        if top.get("announce"):
            trackers.append(_s(top["announce"]))
        for tier in top.get("announce-list") or []:
            for u in tier if isinstance(tier, list) else [tier]:
                if isinstance(u, bytes) and _s(u) not in trackers:
                    trackers.append(_s(u))
        for i, u in enumerate(trackers[:30], 1):
            passkeys += _tracker(r, "Tracker" if len(trackers) == 1 else f"Tracker {i}", u)
        if len(trackers) > 30:
            r.add(G, "Weitere Tracker", fmt.num(len(trackers) - 30))
        if passkeys:
            r.warnings.append("Torrent enthält einen persönlichen Tracker-Schlüssel (Passkey)")
        if info.get("private") == 1:
            r.add(G, "Privat", "ja: nur über die eingetragenen Tracker (kein DHT, kein Peer-Austausch)",
                  risk=RISK_INFO, note="typisch für geschlossene Tracker mit Benutzerkonten")
        if info.get("source"):
            r.add(G, "Quelle (source)", _s(info["source"], enc), risk=RISK_INFO,
                  note="Kennzeichen des Trackers, für den die Datei erstellt wurde")
        # Info-Hash: Kennung des Torrents in Schwärmen, Magnet-Links und auf Tracker-Seiten
        if span:
            raw = b[span[0]:span[1]]
            if has_v1 or version != 2:
                h1 = hashlib.sha1(raw).hexdigest()
                r.add(G, "Info-Hash (v1)", h1, risk=RISK_INFO, cat=CAT_LINK_ID,
                      note="eindeutige Kennung; damit lässt sich der Torrent im Netz wiederfinden")
            if version == 2:
                r.add(G, "Info-Hash (v2)", hashlib.sha256(raw).hexdigest(), risk=RISK_INFO, cat=CAT_LINK_ID)
        # Dateien
        files: list[tuple[str, int, dict]] = []
        if has_v1 or "file tree" not in info:
            files = _files_v1(info, enc) if info else []
        elif isinstance(info.get("file tree"), dict):
            _files_v2(info["file tree"], _s(_pref(info, "name", enc), enc), files)
        real = [x for x in files if not _is_padding(x[0], x[2])]
        padding = len(files) - len(real)
        total = sum(x[1] for x in real)
        if files:
            r.add(G, "Inhalt", ("1 Datei" if len(real) == 1 else f"{fmt.num(len(real))} Dateien") + f", {fmt.size(total)}" +
                  (f" (+ {fmt.num(padding)} Füllblöcke)" if padding else ""))
        pl = info.get("piece length")
        if isinstance(pl, int) and pl > 0:
            pieces = len(info["pieces"]) // 20 if isinstance(info.get("pieces"), bytes) else None
            r.add(G, "Teilstücke", (f"{fmt.num(pieces)} × " if pieces is not None else "") + fmt.size(pl, exact=False))
        os_hits: Counter = Counter()
        users: set[str] = set()
        mtimes = False
        for path, size, fe in real[:MAX_FILES]:
            extra = []
            attrs = _s(fe.get("attr", b""))
            if "h" in attrs:
                extra.append("versteckt")
            if "x" in attrs:
                extra.append("ausführbar")
            if "l" in attrs and fe.get("symlink path"):
                extra.append("Verknüpfung → " + "/".join(_s(p) for p in fe["symlink path"] if isinstance(p, bytes)))
            if isinstance(fe.get("mtime"), int):
                extra.append("geändert " + _time(fe["mtime"]))
            r.add(G_FILES, path[:400], fmt.size(size, exact=False) + (f" ({', '.join(extra)})" if extra else ""),
                  cat=CAT_TEXT)
        for path, _size, fe in real:
            low = path.lower().replace("\\", "/")
            for part in low.split("/"):
                if part in _OS_TRACES:
                    os_hits[_OS_TRACES[part]] += 1
                elif part.startswith("._"):
                    os_hits["macOS"] += 1
            if (u := user_of_path(path)):
                users.add(u)
            mtimes = mtimes or isinstance(fe.get("mtime"), int)
        if len(real) > MAX_FILES:
            r.add(G_FILES, "Weitere Dateien", fmt.num(len(real) - MAX_FILES))
        if os_hits:
            r.add(G, "Systemspuren in der Dateiliste", ", ".join(f"{k} ({n})" for k, n in os_hits.most_common()),
                  risk=RISK_INFO, note="mitgepackte Hilfsdateien verraten das Betriebssystem des Erstellers")
        for u in sorted(users):
            r.add(G, "Benutzername aus Pfad", u, risk=RISK_WARN, cat=CAT_PERSON)
        if mtimes:
            r.add(G, "Änderungszeiten der Dateien", "enthalten", risk=RISK_INFO, cat=CAT_TIME,
                  note="vom Rechner des Erstellers übernommen")
        # Web-Seeds und DHT-Knoten
        for key, label in (("url-list", "Web-Seed"), ("httpseeds", "HTTP-Seed")):
            v = top.get(key)
            for u in (v if isinstance(v, list) else [v] if v else [])[:10]:
                r.add(G_MORE, label, _s(u)[:500], risk=RISK_INFO,
                      note="Server, von dem die Daten auch direkt geladen werden können")
        for node in (top.get("nodes") or [])[:10]:
            if not (isinstance(node, list) and len(node) == 2):
                continue
            host, port = _s(node[0]), node[1]
            if host.lower() in _BOOTSTRAP:
                r.add(G_MORE, "DHT-Knoten", f"{host}:{port} (öffentlicher Einstiegsknoten)")
                continue
            try:
                ip = ipaddress.ip_address(host)
                private = ip.is_private
            except ValueError:
                private = None
            r.add(G_MORE, "DHT-Knoten", f"{host}:{port}", risk=RISK_WARN,
                  note="im Heimnetz-Bereich: Rechner des Erstellers" if private else
                  "oft der Rechner des Erstellers (seine IP-Adresse)")
            if "DHT-Knoten mit möglicher IP-Adresse des Erstellers" not in r.warnings:
                r.warnings.append("DHT-Knoten mit möglicher IP-Adresse des Erstellers")
        # übrige Schlüssel roh
        known_top = {"announce", "announce-list", "comment", "comment.utf-8", "created by", "created by.utf-8",
                     "creation date", "encoding", "info", "url-list", "httpseeds", "nodes", "piece layers"}
        known_info = {"name", "name.utf-8", "piece length", "pieces", "length", "files", "private", "source",
                      "meta version", "file tree", "md5sum"}
        if enc.lower() not in ("utf-8", "utf8"):
            r.add(G_MORE, "Zeichensatz", enc)
        if "piece layers" in top:
            r.add(G_MORE, "Piece layers (v2)", f"{fmt.num(len(top['piece layers']))} Einträge"
                  if isinstance(top["piece layers"], dict) else "vorhanden")
        for k, v in list(top.items()) + [(f"info.{k}", v) for k, v in info.items()]:
            base = k[5:] if k.startswith("info.") else k
            if (k.startswith("info.") and base in known_info) or (not k.startswith("info.") and k in known_top):
                continue
            if base in ("publisher", "publisher.utf-8"):  # BitComet: Name des Erstellers aus den Einstellungen
                r.add(G_MORE, "Herausgeber (publisher)", _raw(v), risk=RISK_WARN, cat=CAT_PERSON,
                      note="vom Ersteller im Programm eingetragener Name")
                continue
            r.add(G_MORE, k, _raw(v), risk=RISK_INFO)
            if k in ("publisher", "publisher-url", "publisher.utf-8", "info.publisher", "info.x_cross_seed",
                     "info.unique"):
                r.groups[G_MORE][-1].note = "Zusatzfeld des Erstell-Programms bzw. Trackers"
        if end < len(b):
            r.add(G_MORE, "Daten nach dem Ende", fmt.size(len(b) - end), risk=RISK_WARN,
                  note="gehören nicht zum Torrent")
        return r


def _is_padding(path: str, fe: dict) -> bool:
    a = fe.get("attr")
    return (isinstance(a, bytes) and b"p" in a) or "_____padding_file_" in path or "/.pad/" in f"/{path}"


def _raw(v, depth: int = 0) -> str:
    if isinstance(v, bytes):
        try:
            s = v.decode("utf-8")
            return s[:300] if s.isprintable() else v.hex()[:120]
        except UnicodeDecodeError:
            return f"{len(v)} B binär ({v[:24].hex()}…)" if len(v) > 24 else v.hex()
    if isinstance(v, list):
        return "[" + ", ".join(_raw(x, depth + 1) for x in v[:8]) + (" …" if len(v) > 8 else "") + "]" \
            if depth < 3 else f"[{len(v)} Einträge]"
    if isinstance(v, dict):
        return "{" + ", ".join(f"{k}: {_raw(x, depth + 1)}" for k, x in list(v.items())[:8]) + \
            (" …" if len(v) > 8 else "") + "}" if depth < 3 else f"{{{len(v)} Einträge}}"
    return str(v)
